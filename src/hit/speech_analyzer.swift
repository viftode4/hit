import AVFoundation
import CoreMedia
import Foundation
import Speech

struct TimedText: Codable {
    let word: String
    let start: Double
    let end: Double
}

struct Transcript: Codable {
    let words: [TimedText]
    let segments: [TimedText]
}

struct AssetStatus: Codable {
    let locale: String?
    let asset_status: String
}

func reportAssetStatus(_ status: String, locale: Locale? = nil) throws {
    let report = AssetStatus(locale: locale?.identifier(.bcp47), asset_status: status)
    FileHandle.standardOutput.write(try JSONEncoder().encode(report))
}

func reportTranscript(_ transcript: Transcript) throws {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    FileHandle.standardOutput.write(try encoder.encode(transcript))
}

func containsSignal(_ reader: AVAudioFile) throws -> Bool {
    guard let buffer = AVAudioPCMBuffer(pcmFormat: reader.processingFormat, frameCapacity: 16_000),
          let samples = buffer.floatChannelData else { return true }
    let channelCount = Int(reader.processingFormat.channelCount)
    defer { reader.framePosition = 0 }
    while reader.framePosition < reader.length {
        try reader.read(into: buffer)
        if buffer.frameLength == 0 { break }
        for channel in 0..<channelCount {
            let frames = UnsafeBufferPointer(start: samples[channel], count: Int(buffer.frameLength))
            if frames.contains(where: { $0 != 0 }) { return true }
        }
    }
    return false
}

let args = CommandLine.arguments.dropFirst()
guard let input = args.first else {
    FileHandle.standardError.write(Data("Expected INPUT.wav LOCALE [--asset-install] or --asset-status LOCALE.\n".utf8))
    exit(2)
}

let statusOnly = input == "--asset-status"
guard SpeechTranscriber.isAvailable else {
    if statusOnly {
        try reportAssetStatus("unavailable")
        exit(0)
    }
    FileHandle.standardError.write(Data("SpeechAnalyzer is unavailable on this Mac.\n".utf8))
    exit(2)
}
let language = Locale(identifier: args.dropFirst().first ?? "en_US")
guard let locale = await SpeechTranscriber.supportedLocale(equivalentTo: language) else {
    if statusOnly {
        try reportAssetStatus("unsupported")
        exit(0)
    }
    FileHandle.standardError.write(Data("Unsupported locale: \(language)\n".utf8))
    exit(2)
}
let transcriber = SpeechTranscriber(
    locale: locale, transcriptionOptions: [], reportingOptions: [], attributeOptions: [.audioTimeRange]
)
let status = await AssetInventory.status(forModules: [transcriber])
if statusOnly {
    try reportAssetStatus(String(describing: status), locale: locale)
    exit(0)
}
FileHandle.standardError.write(Data("Speech asset \(locale): \(status)\n".utf8))
do {
    if status != .installed {
        guard args.contains("--asset-install") else {
            FileHandle.standardError.write(Data("Run once with --install-asset to allow the locale download.\n".utf8))
            exit(2)
        }
        if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
            try await request.downloadAndInstall()
        }
    }

    let reader = try AVAudioFile(forReading: URL(fileURLWithPath: input))
    if try !containsSignal(reader) {
        try reportTranscript(Transcript(words: [], segments: []))
        exit(0)
    }
    let analyzer = SpeechAnalyzer(modules: [transcriber])
    let reading = Task {
        var words: [TimedText] = []
        var segments: [TimedText] = []
        for try await result in transcriber.results where result.isFinal {
            let text = String(result.text.characters).trimmingCharacters(in: .whitespacesAndNewlines)
            if text.isEmpty { continue }
            segments.append(TimedText(word: text, start: result.range.start.seconds, end: result.range.end.seconds))
            for run in result.text.runs {
                guard let range = run.audioTimeRange else { continue }
                let word = String(result.text[run.range].characters).trimmingCharacters(in: .whitespacesAndNewlines)
                if !word.isEmpty {
                    words.append(TimedText(word: word, start: range.start.seconds, end: range.end.seconds))
                }
            }
        }
        return Transcript(words: words, segments: segments)
    }
    try await analyzer.start(inputAudioFile: reader, finishAfterFile: true)
    try await reportTranscript(reading.value)
} catch {
    FileHandle.standardError.write(Data("Speech analysis failed: \(error.localizedDescription)\n".utf8))
    exit(1)
}
