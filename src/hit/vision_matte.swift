import AVFoundation
import CoreVideo
import Foundation
import Vision

guard CommandLine.arguments.count == 5,
      let seedX = Double(CommandLine.arguments[3]),
      let seedY = Double(CommandLine.arguments[4]) else {
    fatalError("usage: vision_matte INPUT.mov OUTPUT_DIR X Y")
}

let input = URL(fileURLWithPath: CommandLine.arguments[1])
let dest = URL(fileURLWithPath: CommandLine.arguments[2])
let maskFile = dest.appendingPathComponent("vision-mask.gray")
let reportFile = dest.appendingPathComponent("vision-metrics.json")
let asset = AVURLAsset(url: input)
guard let video = asset.tracks(withMediaType: .video).first else {
    fatalError("Missing video track.")
}
let reader = try AVAssetReader(asset: asset)
let stream = AVAssetReaderTrackOutput(track: video, outputSettings: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
])
stream.alwaysCopiesSampleData = false
reader.add(stream)
guard reader.startReading() else { fatalError("Could not start decoding.") }
guard FileManager.default.createFile(atPath: maskFile.path, contents: nil) else { fatalError("Could not create matte.") }
let output = try FileHandle(forWritingTo: maskFile)
defer { try? output.close() }

func labels(_ image: CVPixelBuffer) -> (Int, Int, [UInt8]) {
    CVPixelBufferLockBaseAddress(image, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(image, .readOnly) }
    let w = CVPixelBufferGetWidth(image), h = CVPixelBufferGetHeight(image)
    let stride = CVPixelBufferGetBytesPerRow(image)
    let pixels = CVPixelBufferGetBaseAddress(image)!.assumingMemoryBound(to: UInt8.self)
    var rows = [UInt8]()
    rows.reserveCapacity(w * h)
    for y in 0..<h {
        rows.append(contentsOf: UnsafeBufferPointer(start: pixels + y * stride, count: w))
    }
    return (w, h, rows)
}

func matte(_ image: CVPixelBuffer) -> [UInt8] {
    if CVPixelBufferGetPixelFormatType(image) == kCVPixelFormatType_OneComponent8 {
        return labels(image).2
    }
    precondition(CVPixelBufferGetPixelFormatType(image) == kCVPixelFormatType_OneComponent32Float)
    CVPixelBufferLockBaseAddress(image, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(image, .readOnly) }
    let w = CVPixelBufferGetWidth(image), h = CVPixelBufferGetHeight(image)
    let stride = CVPixelBufferGetBytesPerRow(image) / MemoryLayout<Float>.stride
    let pixels = CVPixelBufferGetBaseAddress(image)!.assumingMemoryBound(to: Float.self)
    var bytes = [UInt8](repeating: 0, count: w * h)
    for y in 0..<h {
        for x in 0..<w {
            bytes[y*w+x] = UInt8((min(1, max(0, pixels[y*stride+x])) * 255).rounded())
        }
    }
    return bytes
}

var previous: [UInt8] = [], previousLabel: UInt8 = 0
var entries: [[String: Any]] = []
var width = 0, height = 0
let begin = ProcessInfo.processInfo.systemUptime
while let sample = stream.copyNextSampleBuffer(), let frame = CMSampleBufferGetImageBuffer(sample) {
    let frameStart = ProcessInfo.processInfo.systemUptime
    width = CVPixelBufferGetWidth(frame)
    height = CVPixelBufferGetHeight(frame)
    let handler = VNImageRequestHandler(cvPixelBuffer: frame)
    let request = VNGenerateForegroundInstanceMaskRequest()
    try handler.perform([request])
    var metrics: [String: Any] = [
        "t": CMSampleBufferGetPresentationTimeStamp(sample).seconds, "instance": 0, "coverage": 0.0,
    ]
    var alpha = [UInt8](repeating: 0, count: width * height)
    if let observation = request.results?.first, !observation.allInstances.isEmpty {
        let (mw, mh, current) = labels(observation.instanceMask)
        var total = [Int](repeating: 0, count: 256)
        var overlap = total
        var nearSeed = total
        var xSum = total
        var ySum = total
        var previousCount = 0
        let sx = Int(seedX * Double(mw)), sy = Int(seedY * Double(mh))
        for i in current.indices {
            let label = Int(current[i])
            total[label] += 1
            xSum[label] += i % mw
            ySum[label] += i / mw
            if abs(i % mw - sx) < mw / 22, abs(i / mw - sy) < mh / 22 { nearSeed[label] += 1 }
            if previousLabel > 0, previous.count == current.count, previous[i] == previousLabel {
                previousCount += 1
                overlap[label] += 1
            }
        }
        let possible = Array(observation.allInstances)
        let best = possible.max { left, right in
            if previousCount > 0 {
                let leftIoU = Double(overlap[left]) / Double(previousCount + total[left] - overlap[left])
                let rightIoU = Double(overlap[right]) / Double(previousCount + total[right] - overlap[right])
                return leftIoU < rightIoU
            }
            return nearSeed[left] < nearSeed[right]
        }!
        let iou = previousCount > 0 ? Double(overlap[best]) / Double(previousCount + total[best] - overlap[best]) : 1
        metrics["iouFromPrevious"] = iou
        if (previousCount == 0 && nearSeed[best] > 0) || (previousCount > 0 && iou >= 0.12) {
            let mask = try observation.generateScaledMaskForImage(forInstances: IndexSet(integer: best), from: handler)
            alpha = matte(mask)
            previous = current
            previousLabel = UInt8(best)
            metrics["instance"] = best
            metrics["coverage"] = Double(total[best]) / Double(current.count)
            if entries.isEmpty,
               let other = possible.filter({ $0 != best }).map({ total[$0] }).max() {
                metrics["largestOtherCoverage"] = Double(other) / Double(current.count)
            }
            metrics["centroidX"] = Double(xSum[best]) / Double(total[best] * mw)
            metrics["centroidY"] = Double(ySum[best]) / Double(total[best] * mh)
        }
    }
    try output.write(contentsOf: Data(alpha))
    metrics["wallMs"] = (ProcessInfo.processInfo.systemUptime - frameStart) * 1000
    entries.append(metrics)
}
guard reader.status == .completed else {
    if let error = reader.error { throw error }
    throw CocoaError(.fileReadUnknown)
}
let result: [String: Any] = [
    "width": width, "height": height, "frames": entries,
    "wallSeconds": ProcessInfo.processInfo.systemUptime - begin,
]
let json = try JSONSerialization.data(withJSONObject: result, options: [.prettyPrinted, .sortedKeys])
try json.write(to: reportFile)
