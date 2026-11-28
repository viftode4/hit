import Darwin
import Foundation
import Metal

enum RenderError: Error {
    case invalidArguments
    case noMetalDevice
    case cannotAllocateTextures
    case cannotCreateCommand
    case truncatedFrame
    case readFailed(Int32)
    case writeFailed(Int32)
}

struct Uniforms {
    var phase: Float
    let strength: Float
    var motionGate: Float
}

func readFrame(_ frame: UnsafeMutableRawBufferPointer) throws -> Bool {
    guard let start = frame.baseAddress else { throw RenderError.truncatedFrame }
    var offset = 0
    while offset < frame.count {
        let count = Darwin.read(STDIN_FILENO, start + offset, frame.count - offset)
        if count == 0 {
            if offset > 0 { throw RenderError.truncatedFrame }
            return false
        }
        if count < 0 {
            if errno == EINTR { continue }
            throw RenderError.readFailed(errno)
        }
        offset += count
    }
    return true
}

func writeFrame(_ frame: UnsafeRawBufferPointer) throws {
    guard let start = frame.baseAddress else { throw RenderError.truncatedFrame }
    var offset = 0
    while offset < frame.count {
        let count = Darwin.write(STDOUT_FILENO, start + offset, frame.count - offset)
        if count < 0 && errno == EINTR { continue }
        if count <= 0 { throw RenderError.writeFailed(errno) }
        offset += count
    }
}

func motionCoverage(_ frame: UnsafeRawBufferPointer, width: Int, height: Int,
                    previous: inout [Float]) -> Float {
    // A sparse image-wide comparison suppresses echoes across cuts and fast pans.
    let columns = 24
    let rows = 32
    var changes = 0
    for row in 0..<rows {
        for column in 0..<columns {
            let x = (2 * column + 1) * width / (2 * columns)
            let y = (2 * row + 1) * height / (2 * rows)
            let p = 4 * (y * width + x)
            let luma = (0.0722 * Float(frame[p]) + 0.7152 * Float(frame[p + 1])
                        + 0.2126 * Float(frame[p + 2])) / 255
            let i = row * columns + column
            if abs(luma - previous[i]) > 0.12 { changes += 1 }
            previous[i] = luma
        }
    }
    return Float(changes) / Float(columns * rows)
}

func render() throws {
    let args = CommandLine.arguments
    guard args.count == 7,
          let width = Int(args[1]), width > 0,
          let height = Int(args[2]), height > 0,
          let frames = Int(args[3]), frames > 0,
          let strength = Float(args[5]), (0...1).contains(strength)
    else { throw RenderError.invalidArguments }

    guard let device = MTLCreateSystemDefaultDevice(),
          let queue = device.makeCommandQueue()
    else { throw RenderError.noMetalDevice }
    let shader = try String(contentsOfFile: args[6], encoding: .utf8)
    let library = try device.makeLibrary(source: shader, options: nil)
    guard let function = library.makeFunction(name: args[4]) else { throw RenderError.invalidArguments }
    let pipeline = try device.makeComputePipelineState(function: function)
    let descriptor = MTLTextureDescriptor.texture2DDescriptor(
        pixelFormat: .bgra8Unorm, width: width, height: height, mipmapped: false
    )
    descriptor.storageMode = .shared
    descriptor.usage = .shaderRead
    let useHistory = args[4] == "afterimage" || args[4] == "mosh"
    let historyCount = useHistory ? 8 : 1
    var history = [MTLTexture]()
    for _ in 0..<historyCount {
        guard let texture = device.makeTexture(descriptor: descriptor) else { throw RenderError.cannotAllocateTextures }
        history.append(texture)
    }
    descriptor.usage = .shaderWrite
    guard let output = device.makeTexture(descriptor: descriptor) else { throw RenderError.cannotAllocateTextures }

    let rowBytes = width * 4
    let region = MTLRegionMake2D(0, 0, width, height)
    let grid = MTLSize(width: width, height: height, depth: 1)
    let threads = pipeline.threadExecutionWidth
    let group = MTLSize(width: threads, height: pipeline.maxTotalThreadsPerThreadgroup / threads, depth: 1)
    var frame = [UInt8](repeating: 0, count: rowBytes * height)
    var uniforms = Uniforms(phase: 0, strength: strength, motionGate: 1)
    var footprint = [Float](repeating: 0, count: 24 * 32)
    var framesSinceCut = 14
    var index = 0
    while try frame.withUnsafeMutableBytes({ try readFrame($0) }) {
        try autoreleasepool {
            let source = history[index % historyCount]
            frame.withUnsafeBytes {
                source.replace(region: region, mipmapLevel: 0, withBytes: $0.baseAddress!, bytesPerRow: rowBytes)
                if useHistory {
                    let coverage = motionCoverage($0, width: width, height: height, previous: &footprint)
                    framesSinceCut = index > 0 && coverage > 0.67 ? 0 : framesSinceCut + 1
                    let recovery = max(0, min(1, Float(framesSinceCut - 7) / 7))
                    let diffuseMotion = max(0, min(1, (coverage - 0.32) / 0.33))
                    let target = recovery * (1 - diffuseMotion)
                    uniforms.motionGate = min(target, 0.52 * uniforms.motionGate + 0.48 * target)
                }
            }
            guard let command = queue.makeCommandBuffer(),
                  let encoder = command.makeComputeCommandEncoder()
            else { throw RenderError.cannotCreateCommand }

            uniforms.phase = min(1, Float(index) / Float(max(1, frames - 1)))
            encoder.setComputePipelineState(pipeline)
            encoder.setTexture(source, index: 0)
            encoder.setTexture(output, index: 1)
            if useHistory {
                encoder.setTexture(history[max(0, index - 3) % historyCount], index: 2)
                encoder.setTexture(history[max(0, index - 7) % historyCount], index: 3)
            }
            encoder.setBytes(&uniforms, length: MemoryLayout<Uniforms>.stride, index: 0)
            encoder.dispatchThreads(grid, threadsPerThreadgroup: group)
            encoder.endEncoding()
            command.commit()
            command.waitUntilCompleted()
            if let error = command.error { throw error }
            frame.withUnsafeMutableBytes {
                output.getBytes($0.baseAddress!, bytesPerRow: rowBytes, from: region, mipmapLevel: 0)
            }
            try frame.withUnsafeBytes { try writeFrame($0) }
        }
        index += 1
    }
    if index != frames { throw RenderError.truncatedFrame }
}

do {
    try render()
} catch {
    let message = "Hit Metal renderer: \(error)\n"
    FileHandle.standardError.write(Data(message.utf8))
    exit(EXIT_FAILURE)
}
