import CoreML
import CoreVideo
import Foundation
import ImageIO
import Vision

struct BenchmarkError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

func measure<T>(_ label: String, _ run: () throws -> T) rethrows -> T {
    let start = DispatchTime.now().uptimeNanoseconds
    defer {
        let elapsed = Double(DispatchTime.now().uptimeNanoseconds - start) / 1e6
        print("\(label)=\(String(format: "%.2f", elapsed))")
    }
    return try run()
}

func main() throws {
    let args = CommandLine.arguments
    guard args.count == 4 else {
        throw BenchmarkError("Usage: infer-depth MODEL IMAGE OUT.f32 or infer-depth --compile PACKAGE OUT.mlmodelc")
    }
    if args[1] == "--compile" {
        let source = URL(fileURLWithPath: args[2])
        let compiled = try measure("compile_ms") { try MLModel.compileModel(at: source) }
        defer { try? FileManager.default.removeItem(at: compiled) }
        try FileManager.default.copyItem(at: compiled, to: URL(fileURLWithPath: args[3]))
        return
    }
    let source = URL(fileURLWithPath: args[1])
    let compiled = try source.pathExtension == "mlpackage"
        ? measure("compile_ms") { try MLModel.compileModel(at: source) }
        : source
    defer {
        if compiled != source { try? FileManager.default.removeItem(at: compiled) }
    }
    let config = MLModelConfiguration()
    config.computeUnits = .all
    let model = try measure("load_ms") { try MLModel(contentsOf: compiled, configuration: config) }
    guard model.modelDescription.inputDescriptionsByName.count == 1,
          let (inputName, description) = model.modelDescription.inputDescriptionsByName.first,
          let constraint = description.imageConstraint else {
        throw BenchmarkError("Expected one image input")
    }
    let inputURL = URL(fileURLWithPath: args[2])
    let input = try measure("preprocess_ms") {
        try MLFeatureValue(imageAt: inputURL, constraint: constraint, options: [
            .cropAndScale: VNImageCropAndScaleOption.scaleFill.rawValue
        ])
    }
    let features = try MLDictionaryFeatureProvider(dictionary: [inputName: input])
    let prediction = try measure("predict_ms") { try model.prediction(from: features) }
    guard let name = prediction.featureNames.first, let pixels = prediction.featureValue(for: name)?.imageBufferValue else {
        throw BenchmarkError("Expected an image depth output: \(model.modelDescription.outputDescriptionsByName)")
    }
    let width = CVPixelBufferGetWidth(pixels)
    let height = CVPixelBufferGetHeight(pixels)
    let type = CVPixelBufferGetPixelFormatType(pixels)
    let stride = CVPixelBufferGetBytesPerRow(pixels)
    guard CVPixelBufferLockBaseAddress(pixels, .readOnly) == kCVReturnSuccess else {
        throw BenchmarkError("Could not lock depth image")
    }
    defer { CVPixelBufferUnlockBaseAddress(pixels, .readOnly) }
    guard let base = CVPixelBufferGetBaseAddress(pixels) else { throw BenchmarkError("No depth data") }
    var data = Data(capacity: width * height * 4 + 8)
    var dimensions = [UInt32(width).littleEndian, UInt32(height).littleEndian]
    dimensions.withUnsafeMutableBytes { data.append(contentsOf: $0) }
    var values = [Float]()
    values.reserveCapacity(width * height)
    for y in 0..<height {
        let row = base.advanced(by: y * stride)
        switch type {
        case kCVPixelFormatType_OneComponent16Half:
            let components = row.assumingMemoryBound(to: Float16.self)
            values.append(contentsOf: (0..<width).map { Float(components[$0]) })
        case kCVPixelFormatType_OneComponent32Float:
            let components = row.assumingMemoryBound(to: Float.self)
            values.append(contentsOf: UnsafeBufferPointer(start: components, count: width))
        default:
            throw BenchmarkError("Unexpected depth pixel format \(type)")
        }
    }
    values.withUnsafeMutableBytes { data.append(contentsOf: $0) }
    try data.write(to: URL(fileURLWithPath: args[3]), options: .atomic)
}

do {
    try main()
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(1)
}
