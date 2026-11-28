import AVFoundation
import CoreML
import CoreVideo
import Foundation

let arguments = CommandLine.arguments
if arguments.count == 4, arguments[1] == "--compile" {
    let compiled = try MLModel.compileModel(at: URL(fileURLWithPath: arguments[2]))
    try FileManager.default.moveItem(at: compiled, to: URL(fileURLWithPath: arguments[3]))
    exit(0)
}
guard arguments.count == 8,
      let left = Int(arguments[4]), let top = Int(arguments[5]),
      let width = Int(arguments[6]), let height = Int(arguments[7]),
      left >= 0, top >= 0, width > 0, height > 0, left + width <= 1280, top + height <= 720 else {
    fatalError("Expected model, video, output directory and valid left, top, width, height.")
}

let config = MLModelConfiguration()
config.computeUnits = .cpuAndNeuralEngine
let began = ProcessInfo.processInfo.systemUptime
let model = try MLModel(contentsOf: URL(fileURLWithPath: arguments[1]), configuration: config)
let asset = AVURLAsset(url: URL(fileURLWithPath: arguments[2]))
guard let track = try await asset.loadTracks(withMediaType: .video).first else {
    throw CocoaError(.fileReadCorruptFile)
}
let reader = try AVAssetReader(asset: asset)
let video = AVAssetReaderTrackOutput(track: track, outputSettings: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
])
video.alwaysCopiesSampleData = false
reader.add(video)
guard reader.startReading() else { throw CocoaError(.fileReadCorruptFile) }
let directory = URL(fileURLWithPath: arguments[3])
let matte = directory.appendingPathComponent("rvm-mask.gray")
guard FileManager.default.createFile(atPath: matte.path, contents: nil) else {
    throw CocoaError(.fileWriteUnknown)
}
let output = try FileHandle(forWritingTo: matte)
defer { try? output.close() }
var recurrentState = [String: Any]()
var frames = [[String: Any]]()
var previous = [UInt8](repeating: 0, count: width * height)
var previousCount = 0
let prepared = ProcessInfo.processInfo.systemUptime

while let sample = video.copyNextSampleBuffer(), let source = CMSampleBufferGetImageBuffer(sample) {
    let start = ProcessInfo.processInfo.systemUptime
    recurrentState["src"] = MLFeatureValue(pixelBuffer: source)
    let prediction = try model.prediction(from: MLDictionaryFeatureProvider(dictionary: recurrentState))
    guard let alpha = prediction.featureValue(for: "pha")?.imageBufferValue,
          CVPixelBufferGetPixelFormatType(alpha) == kCVPixelFormatType_OneComponent8,
          CVPixelBufferGetWidth(alpha) == 1280, CVPixelBufferGetHeight(alpha) == 720 else {
        throw CocoaError(.coderInvalidValue)
    }
    CVPixelBufferLockBaseAddress(alpha, .readOnly)
    var bytes = [UInt8](repeating: 0, count: width * height)
    let stride = CVPixelBufferGetBytesPerRow(alpha)
    let pixels = CVPixelBufferGetBaseAddress(alpha)!.assumingMemoryBound(to: UInt8.self)
    var selected = 0, together = 0, xSum = 0, ySum = 0
    for y in 0..<height {
        let row = pixels + (y + top) * stride + left
        for x in 0..<width {
            let index = y * width + x
            let value = row[x]
            bytes[index] = value
            if value > 127 {
                selected += 1
                xSum += x
                ySum += y
                if previous[index] > 127 { together += 1 }
            }
        }
    }
    CVPixelBufferUnlockBaseAddress(alpha, .readOnly)
    try output.write(contentsOf: Data(bytes))
    for index in 1...4 {
        recurrentState["r\(index)i"] = prediction.featureValue(for: "r\(index)o")
    }
    let union = selected + previousCount - together
    var frame: [String: Any] = [
        "t": CMSampleBufferGetPresentationTimeStamp(sample).seconds,
        "instance": selected == 0 ? 0 : 1,
        "coverage": Double(selected) / Double(width * height),
        "iouFromPrevious": previousCount == 0 ? 1.0 : Double(together) / Double(union),
        "wallMs": (ProcessInfo.processInfo.systemUptime - start) * 1000,
    ]
    if selected > 0 {
        frame["centroidX"] = Double(xSum) / Double(selected * width)
        frame["centroidY"] = Double(ySum) / Double(selected * height)
    }
    frames.append(frame)
    previous = bytes
    previousCount = selected
}
guard reader.status == .completed else { throw reader.error ?? CocoaError(.fileReadCorruptFile) }
var usage = rusage()
getrusage(RUSAGE_SELF, &usage)
let report: [String: Any] = [
    "width": width, "height": height, "frames": frames,
    "wallSeconds": ProcessInfo.processInfo.systemUptime - began,
    "prepareSeconds": prepared - began,
    "peakRssBytes": usage.ru_maxrss,
]
let data = try JSONSerialization.data(withJSONObject: report)
try data.write(to: directory.appendingPathComponent("rvm-metrics.json"))
