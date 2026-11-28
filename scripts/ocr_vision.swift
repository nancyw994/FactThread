// Local OCR adapter for macOS (Apple Vision). No network, no model download.
// Usage: ocr_vision <image-path> [lang,lang...]
// Prints JSON: {"lines":[{"text":..,"confidence":0..1,"bbox":[x,y,w,h]}], "engine":"macos_vision"}
// bbox is normalised, origin top-left. Exit code 2 on any failure.
import Foundation
import Vision
import CoreGraphics
import ImageIO

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
    exit(2)
}
let args = CommandLine.arguments
guard args.count >= 2 else { fail("usage: ocr_vision <image> [langs]") }
let url = URL(fileURLWithPath: args[1])
guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(src, 0, nil) else { fail("cannot decode image") }
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = false
if args.count >= 3 {
    request.recognitionLanguages = args[2].split(separator: ",").map(String.init)
}
let handler = VNImageRequestHandler(cgImage: image, options: [:])
do { try handler.perform([request]) } catch { fail("vision failed: \(error)") }
var lines: [[String: Any]] = []
let observations = (request.results ?? []).sorted {
    // top-to-bottom reading order (Vision's origin is bottom-left)
    if abs($0.boundingBox.maxY - $1.boundingBox.maxY) > 0.01 { return $0.boundingBox.maxY > $1.boundingBox.maxY }
    return $0.boundingBox.minX < $1.boundingBox.minX
}
for obs in observations {
    guard let cand = obs.topCandidates(1).first else { continue }
    let b = obs.boundingBox
    lines.append([
        "text": cand.string,
        "confidence": Double(cand.confidence),
        "bbox": [Double(b.minX), Double(1 - b.maxY), Double(b.width), Double(b.height)],
    ])
}
let out: [String: Any] = ["lines": lines, "engine": "macos_vision"]
let data = try! JSONSerialization.data(withJSONObject: out, options: [])
FileHandle.standardOutput.write(data)
