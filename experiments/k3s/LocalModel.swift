import Foundation
import FoundationModels

@main
struct LocalModel {
    static func main() async {
        guard SystemLanguageModel.default.isAvailable else { exit(2) }
        if CommandLine.arguments.dropFirst().first == "--check" { return }
        let bytes = FileHandle.standardInput.readDataToEndOfFile()
        guard bytes.count <= 16384, let prompt = String(data: bytes, encoding: .utf8), !prompt.isEmpty else { exit(3) }
        do {
            let session = LanguageModelSession(instructions: "You are a concise assistant in Orka Bridge. Answer the user's request directly. Do not claim to have used tools.")
            let options = GenerationOptions(samplingMode: .greedy, maximumResponseTokens: 256)
            let answer = try await session.respond(to: prompt, options: options)
            let data = Data(answer.content.utf8)
            guard !data.isEmpty, data.count <= 16384 else { exit(4) }
            FileHandle.standardOutput.write(data)
        } catch {
            exit(5)
        }
    }
}
