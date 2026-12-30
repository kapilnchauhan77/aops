import SwiftUI
import AppKit
import UniformTypeIdentifiers

private struct ReviewFile: Codable, Identifiable {
    let path: String
    let additions: Int
    let deletions: Int
    let summary: String
    let patch: String
    let status: String
    let group: String?
    let related: [String]?
    struct Landmark: Codable {
        let name: String
        let line: Int
        let path: String?
    }
    var landmarks: [Landmark]? = nil
    var cases: [Landmark]? = nil
    var id: String { path }
    var name: String { (path as NSString).lastPathComponent }
    var folder: String { (path as NSString).deletingLastPathComponent }
}

private struct Suggestion: Decodable {
    let original: String
    let code: String
    let test: String
}

private struct Finding: Decodable, Identifiable {
    let path: String
    let line: Int
    let severity: String
    let body: String
    let fix: String?
    let suggestion: Suggestion?
    var kind: String? = nil
    var context: String {
        guard let fix, !fix.isEmpty else { return body }
        return body + "\n\nSuggested fix and test\n" + fix
    }
    var id: String { "\(path):\(line):\(severity):\(body)" }
}

private struct Citation: Decodable, Hashable {
    let path: String
    let line: Int
}

private struct RelatedLine: Decodable, Hashable {
    let path: String
    let line: Int
    let name: String
}

// One malformed match must not discard the answer it arrived with.
private struct LossyRelatedLine: Decodable {
    let value: RelatedLine?
    init(from decoder: Decoder) throws { value = try? RelatedLine(from: decoder) }
}

private func relatedMatches(_ lines: [LossyRelatedLine]?) -> [RelatedLine] {
    Array((lines ?? []).compactMap(\.value)
        .filter { $0.line > 0 && !$0.path.isEmpty && !$0.name.isEmpty }.prefix(3))
}

private struct SecurityFinding: Decodable, Identifiable {
    let code: String
    let path: String
    let line: Int
    let message: String
    let severity: String?
    var id: String { "\(code):\(path):\(line):\(message)" }
}

private struct VAPTReport: Decodable {
    let status: String
    let message: String
    var summary: String {
        guard ["not_requested", "passed", "missing", "expired", "blocked"].contains(status),
              message.hasPrefix("VAPT") else { return "VAPT unknown" }
        return ["missing", "expired", "blocked"].contains(status) ? "Release blocked. " + message : message
    }
}

private struct SecurityReport: Decodable {
    let status: String
    let checked: Int
    let total: Int
    let findings: [SecurityFinding]
    var summary: String {
        let label = ["passed": "Passed", "blocked": "Blocked", "incomplete": "Incomplete"][status] ?? "Incomplete"
        return "Local checks · \(label) · \(checked)/\(total) \(total == 1 ? "file" : "files")"
    }
}

private struct Response: Decodable {
    var title: String?
    var repo: String?
    var revision: String?
    var source: String?
    var files: [ReviewFile]?
    var findings: [Finding]?
    var verdict: String?
    var answer: String?
    var overview: String?
    var sections: Int?
    var citations: [Citation]?
    var related_lines: [LossyRelatedLine]?
    var error: String?
    var security: SecurityReport?
    var vapt: VAPTReport?
    var simulation: SimulationResponse?
    var lookup_operator: String?
    var lookup_id: String?
}

private struct DiffLine: Identifiable {
    enum Kind { case context, added, removed, header, note }
    let id: Int
    let kind: Kind
    let old: Int?
    let new: Int?
    let text: String
    var sign: String {
        switch kind {
        case .added: return "+"
        case .removed: return "−"
        default: return " "
        }
    }
}

private struct DiffMatch: Equatable {
    let row: Int
    let range: NSRange
}

private func diffMatches(_ query: String, in rows: [DiffLine]) -> [DiffMatch] {
    guard !query.isEmpty else { return [] }
    return rows.flatMap { row -> [DiffMatch] in
        let text = row.text as NSString
        var range = NSRange(location: 0, length: text.length)
        var matches: [DiffMatch] = []
        while range.length > 0 {
            let found = text.range(of: query, options: [.caseInsensitive, .literal], range: range)
            guard found.location != NSNotFound, found.length > 0 else { break }
            matches.append(DiffMatch(row: row.id, range: found))
            let end = NSMaxRange(found)
            range = NSRange(location: end, length: text.length - end)
        }
        return matches
    }
}

private func githubRevisions(source: String, revision: String) -> (head: String, base: String)? {
    guard let url = URL(string: source), url.scheme == "https", url.host?.lowercased() == "github.com" else { return nil }
    let parts = revision.split(separator: ":", omittingEmptySubsequences: false)
    let hex = CharacterSet(charactersIn: "0123456789abcdefABCDEF")
    guard parts.count == 2, parts.allSatisfy({ $0.count == 40 && $0.unicodeScalars.allSatisfy(hex.contains) }) else { return nil }
    return (String(parts[0].prefix(8)), String(parts[1].prefix(8)))
}

private func parseDiff(_ patch: String) -> [DiffLine] {
    let expression = try? NSRegularExpression(pattern: #"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@"#)
    var old = 0
    var new = 0
    var inHunk = false
    var result: [DiffLine] = []
    var lines = patch.components(separatedBy: "\n")
    if lines.last == "" { lines.removeLast() }
    for (index, line) in lines.enumerated() {
        let range = NSRange(line.startIndex..., in: line)
        if let match = expression?.firstMatch(in: line, range: range),
           let a = Range(match.range(at: 1), in: line),
           let b = Range(match.range(at: 2), in: line),
           let first = Int(line[a]), let second = Int(line[b]) {
            old = first
            new = second
            inHunk = true
            result.append(DiffLine(id: index, kind: .header, old: nil, new: nil, text: line))
        } else if inHunk, let prefix = line.first {
            let body = String(line.dropFirst())
            switch prefix {
            case "+":
                result.append(DiffLine(id: index, kind: .added, old: nil, new: new, text: body))
                new += 1
            case "-":
                result.append(DiffLine(id: index, kind: .removed, old: old, new: nil, text: body))
                old += 1
            case " ":
                result.append(DiffLine(id: index, kind: .context, old: old, new: new, text: body))
                old += 1
                new += 1
            default:
                result.append(DiffLine(id: index, kind: .note, old: nil, new: nil, text: line))
            }
        } else {
            result.append(DiffLine(id: index, kind: .note, old: nil, new: nil, text: line))
        }
    }
    return result
}

private struct Message: Codable {
    let role: String
    let text: String
}

private struct SimulationCase: Codable, Equatable {
    var name: String
    var goal: String
}

private struct SimulationPlan: Codable, Equatable {
    var agents = 4
    var minutes = 3
    var ratio = 600
    var personas = [SimulationCase(name: "Developer", goal: "Complete the main task.")]
    var scenarios = [SimulationCase(name: "Main task", goal: "Use the changed feature and check the result.")]

    var hoursPerAgent: Double { Double(minutes) * Double(ratio) / 60 }

    var validationError: String? {
        guard (1...16).contains(agents), (1...60).contains(minutes), (1...1440).contains(ratio) else {
            return "Use 1 to 16 agents, 1 to 60 minutes, and a ratio of 1 to 1440."
        }
        for (label, cases) in [("personas", personas), ("scenarios", scenarios)] {
            guard (1...8).contains(cases.count) else { return "Use 1 to 8 \(label)." }
            var names = Set<String>()
            for item in cases {
                let name = item.name.trimmingCharacters(in: .whitespacesAndNewlines)
                let goal = item.goal.trimmingCharacters(in: .whitespacesAndNewlines)
                guard (1...64).contains(item.name.count), (1...240).contains(item.goal.count),
                      !name.isEmpty, !goal.isEmpty, Self.isSingleLine(item.name), Self.isSingleLine(item.goal) else {
                    return "Each of the \(label) needs a name of 1 to 64 and a goal of 1 to 240 printable characters."
                }
                guard names.insert(name.lowercased()).inserted else { return "Use unique names for \(label)." }
            }
        }
        return nil
    }

    private static func isSingleLine(_ text: String) -> Bool {
        let forbidden = CharacterSet.controlCharacters.union(.newlines)
        return text.rangeOfCharacter(from: forbidden) == nil
    }
}

private struct SimulationJourney: Decodable, Hashable {
    let agent: Int
    let persona: String
    let scenario: String
    let steps: [String]
    let before: String
    let after: String
    let issue: String
    let benefit: String
    let test: String
    let path: String
    let line: Int
    let severity: String
}

private struct SimulationReport: Decodable {
    let agents: Int
    let completed: Int
    let elapsed_seconds: Double
    let expected: Int
    let gaps: [String]
    let journeys: [SimulationJourney]
}

private struct SimulationResponse: Decodable {
    let revision: String
    let title: String
    let scope: String
    let comparison: Bool
    let saved: Bool
    let plan: SimulationPlan
    let report: SimulationReport?
}

private struct Request: Encodable {
    let action: String
    let source: String
    var revision: String? = nil
    var path: String? = nil
    var question: String? = nil
    var history: [Message]? = nil
    var builder: String? = nil
    var reviewer: String? = nil
    var acceptance_file: String? = nil
    var plan: SimulationPlan? = nil
    var lookup_operator: String? = nil
    var lookup_id: String? = nil
    var lookup_files: [ReviewFile]? = nil
}

private enum BackendError: LocalizedError {
    case unavailable
    case invalid
    case message(String)
    var errorDescription: String? {
        switch self {
        case .unavailable: return "The review backend is unavailable. Check the application launch paths."
        case .invalid: return "The backend returned an invalid response. Try again."
        case .message(let message): return message
        }
    }
}

private enum BackendPhase: String {
    case loading, operatorWork = "operator", checking, fallback, answer

    var label: String {
        switch self {
        case .loading: return "Checking changes"
        case .operatorWork: return "Waiting for AOPS"
        case .checking: return "Checking revision"
        case .fallback: return "Trying another operator"
        case .answer: return "Preparing answer"
        }
    }

    static func decode(_ line: String) -> BackendPhase? {
        guard line.hasPrefix("AOPS_PHASE:") else { return nil }
        return BackendPhase(rawValue: String(line.dropFirst("AOPS_PHASE:".count)))
    }
}

// Discard oversized lines so an unexpected stderr stream cannot grow memory indefinitely.
private struct PhaseReader {
    private var line = Data()
    private var discarding = false

    mutating func consume(_ data: Data) -> [BackendPhase] {
        var phases: [BackendPhase] = []
        for byte in data {
            if byte == 10 {
                if !discarding, let phase = BackendPhase.decode(String(decoding: line, as: UTF8.self)) {
                    phases.append(phase)
                }
                line.removeAll(keepingCapacity: true)
                discarding = false
            } else if !discarding {
                if line.count < 64 { line.append(byte) } else { discarding = true }
            }
        }
        return phases
    }
}

// Launch and stop share a lock so a stop before launch cannot leave a running child.
private final class BackendCall {
    private let lock = NSLock()
    private var process: Process?
    private var stopped = false

    func launch(_ child: Process) throws {
        lock.lock()
        defer { lock.unlock() }
        guard !stopped else { throw CancellationError() }
        try child.run()
        process = child
    }

    func stop() {
        lock.lock()
        defer { lock.unlock() }
        stopped = true
        if let process, process.isRunning { process.terminate() }
    }
}

@discardableResult private func callBackend(python: String, backend: String, request: Request,
                         phase: @escaping (BackendPhase) -> Void = { _ in },
                         completion: @escaping (Result<Response, Error>) -> Void) -> BackendCall {
    let call = BackendCall()
    DispatchQueue.global(qos: .userInitiated).async {
        let process = Process()
        let input = Pipe()
        let output = Pipe()
        let errors = Pipe()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = ["-I", "-B", backend]
        process.standardInput = input
        process.standardOutput = output
        process.standardError = errors
        let result: Result<Response, Error>
        do {
            guard python.hasPrefix("/"), backend.hasPrefix("/") else { throw BackendError.unavailable }
            let data = try JSONEncoder().encode(request)
            try call.launch(process)
            DispatchQueue.global(qos: .userInitiated).async {
                var reader = PhaseReader()
                while true {
                    let chunk = errors.fileHandleForReading.availableData
                    if chunk.isEmpty { break }
                    for stage in reader.consume(chunk) {
                        DispatchQueue.main.async { phase(stage) }
                    }
                }
            }
            DispatchQueue.global(qos: .userInitiated).async {
                try? input.fileHandleForWriting.write(contentsOf: data)
                try? input.fileHandleForWriting.close()
            }
            let responseData = output.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            guard let response = try? JSONDecoder().decode(Response.self, from: responseData) else {
                throw BackendError.invalid
            }
            if let error = response.error { throw BackendError.message(error) }
            guard process.terminationStatus == 0 else { throw BackendError.invalid }
            if request.action == "chat" || request.action == "explain" {
                guard let answer = response.answer, !answer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                else { throw BackendError.invalid }
            }
            result = .success(response)
        } catch {
            result = .failure(error)
        }
        DispatchQueue.main.async { completion(result) }
    }
    return call
}

private struct SimulationSource: Equatable {
    let source: String
    let loadedRevision: String?
}

@MainActor private final class SimulationModel: ObservableObject {
    let python: String
    let backend: String
    @Published private(set) var context: SimulationSource?
    @Published private(set) var info: SimulationResponse?
    @Published var plan = SimulationPlan()
    @Published private(set) var initialPlan = SimulationPlan()
    @Published private(set) var report: SimulationReport?
    @Published private(set) var reportPlan: SimulationPlan?
    @Published private(set) var saved = false
    @Published private(set) var busy: String?
    @Published var error: String?
    @Published var showingResults = false
    @Published var confirmation: String?
    @Published var confirming = false
    @Published var ratioHelp = false
    @Published var outcomeFilter = 0

    private var process: Process?
    private var requestID: UUID?
    private var omitPlanRevision = false

    init(python: String, backend: String) {
        self.python = python
        self.backend = backend
    }

    var edited: Bool { plan != initialPlan }
    var reportIsCurrent: Bool { report != nil && reportPlan == plan }

    func bind(_ next: SimulationSource?) {
        guard context != next else { return }
        cancel()
        context = next
        info = nil
        plan = SimulationPlan()
        initialPlan = SimulationPlan()
        report = nil
        reportPlan = nil
        saved = false
        showingResults = false
        confirmation = nil
        confirming = false
        ratioHelp = false
        outcomeFilter = 0
        omitPlanRevision = false
        error = nil
    }

    func open() {
        guard info == nil, busy == nil else { return }
        request("simulation_plan")
    }

    func resetPlan() {
        plan = initialPlan
        error = nil
    }

    func request(_ action: String, fresh: Bool = false) {
        guard let context, busy == nil else { return }
        let sendsPlan = ["simulation_save", "simulation_suggest", "simulation_run"].contains(action)
        if sendsPlan, let validation = plan.validationError {
            error = validation
            return
        }
        if action != "simulation_plan" && info == nil { return }
        let revision = action == "simulation_plan"
            ? (fresh || omitPlanRevision ? nil : context.loadedRevision) : info?.revision
        let request = Request(action: action, source: context.source, revision: revision,
                              plan: sendsPlan ? plan : nil)
        let submittedPlan = plan
        let id = UUID()
        let child = Process()
        let input = Pipe()
        let output = Pipe()
        child.executableURL = URL(fileURLWithPath: python)
        child.arguments = ["-I", "-B", backend]
        child.standardInput = input
        child.standardOutput = output
        child.standardError = FileHandle.nullDevice
        do {
            guard python.hasPrefix("/"), backend.hasPrefix("/") else { throw BackendError.unavailable }
            let data = try JSONEncoder().encode(request)
            try child.run()
            process = child
            requestID = id
            busy = action
            error = nil
            DispatchQueue.global(qos: .userInitiated).async {
                try? input.fileHandleForWriting.write(contentsOf: data)
                try? input.fileHandleForWriting.close()
            }
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                let responseData = output.fileHandleForReading.readDataToEndOfFile()
                child.waitUntilExit()
                let status = child.terminationStatus
                DispatchQueue.main.async {
                    guard let self, self.requestID == id else { return }
                    self.process = nil
                    self.requestID = nil
                    self.busy = nil
                    do {
                        guard let response = try? JSONDecoder().decode(Response.self, from: responseData) else {
                            throw BackendError.invalid
                        }
                        if let message = response.error { throw BackendError.message(message) }
                        guard status == 0, let simulation = response.simulation,
                              !simulation.revision.isEmpty,
                              action == "simulation_plan" || simulation.revision == revision else {
                            throw BackendError.invalid
                        }
                        if action == "simulation_run" && simulation.report == nil { throw BackendError.invalid }
                        self.saved = simulation.saved
                        switch action {
                        case "simulation_plan":
                            if self.info?.revision != simulation.revision {
                                self.report = nil
                                self.reportPlan = nil
                                self.showingResults = false
                            }
                            self.info = simulation
                            self.initialPlan = simulation.plan
                            self.plan = simulation.plan
                            self.omitPlanRevision = false
                        case "simulation_global":
                            self.plan = simulation.plan
                        case "simulation_suggest":
                            var proposed = simulation.plan
                            proposed.agents = submittedPlan.agents
                            proposed.minutes = submittedPlan.minutes
                            proposed.ratio = submittedPlan.ratio
                            self.plan = proposed
                        case "simulation_run":
                            self.report = simulation.report
                            self.reportPlan = submittedPlan
                            self.outcomeFilter = 0
                            self.showingResults = true
                        default: break
                        }
                    } catch {
                        if action == "simulation_plan" { self.omitPlanRevision = true }
                        self.error = error.localizedDescription
                    }
                }
            }
            let timeout = action == "simulation_run" ? submittedPlan.minutes * 60 + 120 : 180
            DispatchQueue.main.asyncAfter(deadline: .now() + .seconds(timeout)) { [weak self] in
                guard let self, self.requestID == id else { return }
                self.cancel()
                self.error = "The request timed out. Your plan is still available."
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    func cancel() {
        requestID = nil
        if let process, process.isRunning { process.terminate() }
        process = nil
        busy = nil
    }

    func stop() {
        cancel()
        error = "Stopped. Your plan is still available."
    }
}

private struct Jump: Equatable {
    let line: Int
    let token = UUID()
}


private struct ChatEntry: Identifiable {
    enum Delivery { case pending, failed }
    let id = UUID()
    let message: Message
    var citations: [Citation] = []
    var related: [RelatedLine] = []
    var delivery: Delivery? = nil
}

private struct CallerCheck {
    let entry: UUID
    let path: String
    let question: String
}

private func callerCheckDraft(path: String, question: String) -> String {
    "My question about \(path) was\n\(question)\n\n"
        + "Check the callers and existing tests across this PR. Cite the relevant lines "
        + "and flag any missing evidence before suggesting a fix."
}

private struct Activity {
    let id = UUID()
    let action: String
    let path: String
    let started = Date()
    var phase: BackendPhase?
    var entry: UUID?
    var draft: String?
    var draftVersion: Int?
}

private struct ReviewResult {
    let verdict: String
    var label: String {
        switch verdict {
        case "REQUEST_CHANGES": return "AI requested changes"
        case "APPROVE": return "AI requested no changes"
        default: return verdict
        }
    }
    let coverage: String
    let findings: [Finding]
}

private let groups = ["Code", "Tests", "Configuration", "Docs", "Evidence"]

private func priority(_ severity: String) -> Int {
    switch severity.lowercased().replacingOccurrences(of: "_", with: " ").replacingOccurrences(of: "-", with: " ") {
    case "blocker", "critical", "high", "sec01", "sec02": return 0
    case "should fix", "major", "medium", "sec03", "sec04": return 1
    case "nit", "minor", "low": return 2
    default: return 3
    }
}

private func severityLabel(_ severity: String) -> String {
    switch priority(severity) {
    case 0: return "Blocker"
    case 1: return "Should fix"
    case 2: return "Nit"
    default: return "Finding"
    }
}

private struct FindingRow: Identifiable {
    let finding: Finding
    let kind: String
    let code: String?
    let source: String
    var id: String { source + ":" + finding.id + ":" + (code ?? "") }
}

private func combinedFindings(_ report: SecurityReport?, _ ai: [Finding]) -> [FindingRow] {
    var rows = (report?.findings ?? []).map { local in
        let finding = Finding(path: local.path, line: local.line, severity: local.severity ?? local.code,
                              body: local.message, fix: nil, suggestion: nil)
        return FindingRow(finding: finding, kind: "Security", code: local.code, source: "Local check")
    }
    for var finding in ai {
        var kind = finding.kind
        let body = finding.body.trimmingCharacters(in: .whitespacesAndNewlines)
        for marker in ["Security", "Functional"] {
            if let range = body.range(of: "[\(marker)]", options: [.anchored, .caseInsensitive]) {
                kind = kind ?? marker
                finding = Finding(path: finding.path, line: finding.line, severity: finding.severity,
                                  body: String(body[range.upperBound...]).trimmingCharacters(in: .whitespacesAndNewlines),
                                  fix: finding.fix, suggestion: finding.suggestion, kind: kind)
                break
            }
        }
        rows.append(FindingRow(finding: finding, kind: kind == "Security" ? "Security" : "Functional",
                               code: nil, source: "AI review"))
    }
    return rows.enumerated().sorted {
        let left = priority($0.element.finding.severity), right = priority($1.element.finding.severity)
        return left == right ? $0.offset < $1.offset : left < right
    }.map(\.element)
}

private func summarizeReviews(_ reviews: [String: ReviewResult], fileCount: Int) -> String {
    guard !reviews.isEmpty else { return "No AI review" }
    if let all = reviews[""] {
        let scopedLabels = Set(reviews.filter { !$0.key.isEmpty }.map { $0.value.label }).sorted()
        let scoped = scopedLabels.isEmpty ? "" : " · File reviews: " + scopedLabels.joined(separator: ", ")
        return "All changes · " + all.label + scoped
    }
    let labels = Set(reviews.values.map(\.label)).sorted().joined(separator: ", ")
    return "Partial review · \(reviews.count)/\(fileCount) files · " + labels
}

@MainActor private final class ReviewModel: ObservableObject {
    let python: String
    let backend: String
    let simulation: SimulationModel
    @Published var sourceField: String {
        didSet {
            pickerEpoch += 1
            syncSimulation()
        }
    }
    @Published var title = ""
    @Published var repo = ""
    @Published var revision = ""
    @Published var source = ""
    @Published var overview = ""
    @Published var files: [ReviewFile] = []
    @Published var comments: [Finding] = []
    @Published var security: SecurityReport?
    @Published var vapt: VAPTReport?
    @Published var findingFilter = "All"
    @Published private(set) var acceptanceFile: String?
    @Published private(set) var loadFailed = false
    @Published private(set) var reviews: [String: ReviewResult] = [:]
    @Published private(set) var rows: [DiffLine] = []
    @Published var selected = "" {
        didSet {
            rows = current.map { parseDiff($0.patch) } ?? []
            if oldValue != selected { search = "" }
            else { updateMatches() }
        }
    }
    @Published var search = "" {
        didSet { jump = nil; updateMatches() }
    }
    @Published private(set) var matches: [DiffMatch] = []
    @Published private(set) var matchIndex = 0
    @Published var searchVisible = false
    @Published private(set) var searchFocus = UUID()
    @Published var wrapLines = true
    @Published var filter = ""
    @Published var read: Set<String> = []
    @Published var inspector = true
    @Published var reviewDialog = false
    @Published var simulationDialog = false
    @Published var reviewFile = false
    @Published var tab = 0
    @Published var builder = "codex"
    @Published var reviewer = ""
    @Published var sections = 1
    @Published var busy: String?
    @Published var error: String?
    @Published var jump: Jump?
    @Published private var chats: [String: [ChatEntry]] = [:]
    @Published private var drafts: [String: String] = [:]
    private var draftVersions: [String: Int] = [:]
    private var restoredEntries: [String: UUID] = [:]
    @Published var fileScope = false
    @Published private var explanations: [String: Response] = [:]
    @Published var chatFocus: UUID?
    @Published private(set) var activity: Activity?
    private var backendCall: BackendCall?
    private var lookupOperator: String?
    private var lookupID: String?
    private var generation = 0
    private var pickerEpoch = 0
    private var started = false

    init() {
        let args = CommandLine.arguments
        python = args.count >= 3 ? args[1] : ""
        backend = args.count >= 3 ? args[2] : ""
        simulation = SimulationModel(python: python, backend: backend)
        sourceField = args.count >= 4 ? args[3] : ""
    }

    var simulationSource: SimulationSource? {
        let value = sourceField.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else { return nil }
        let loaded = !loadFailed && sourceIsCurrent && !revision.isEmpty
        return SimulationSource(source: value, loadedRevision: loaded ? revision : nil)
    }
    var canSimulate: Bool { busy == nil && simulation.busy == nil && simulationSource != nil }

    private func syncSimulation() {
        let next = simulationSource
        if simulation.context != next {
            simulation.bind(next)
            simulationDialog = false
        }
    }

    func openSimulation() {
        guard canSimulate else { return }
        syncSimulation()
        simulationDialog = true
        simulation.open()
    }

    func simulationLocation(_ journey: SimulationJourney) -> Bool {
        guard sourceIsCurrent, !loadFailed, let info = simulation.info,
              simulation.context?.source == source, simulation.context?.loadedRevision == revision,
              info.revision == revision,
              journey.line > 0,
              let file = files.first(where: { $0.path == journey.path }) else { return false }
        return parseDiff(file.patch).contains { $0.new == journey.line }
    }

    func openSimulationLocation(_ journey: SimulationJourney) {
        guard simulationLocation(journey) else { return }
        simulationDialog = false
        select(journey.path, line: journey.line)
    }

    var sourceIsCurrent: Bool {
        !source.isEmpty && source == sourceField.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    var canAsk: Bool { busy == nil && simulation.busy == nil && sourceIsCurrent && !loadFailed }
    var chatScopeReady: Bool { canAsk && (!fileScope || current != nil) }
    var canSendChat: Bool { chatScopeReady && !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    var canChoosePlan: Bool { canAsk && source.hasPrefix("/") }
    var canClearPlan: Bool { busy == nil && sourceIsCurrent && source.hasPrefix("/") && acceptanceFile != nil }
    var current: ReviewFile? { files.first { $0.path == selected } }
    var orderedFiles: [ReviewFile] {
        files.sorted { groupIndex($0) < groupIndex($1) }
    }
    func groupIndex(_ file: ReviewFile) -> Int {
        groups.firstIndex(of: file.group ?? "Code") ?? 0
    }
    var filtered: [ReviewFile] {
        guard !filter.isEmpty else { return orderedFiles }
        return orderedFiles.filter { $0.path.localizedCaseInsensitiveContains(filter) }
    }
    var additions: Int { files.reduce(0) { $0 + $1.additions } }
    var deletions: Int { files.reduce(0) { $0 + $1.deletions } }
    var orderedIndex: Int { orderedFiles.firstIndex { $0.path == selected } ?? 0 }
    var scope: String { fileScope ? selected : "" }
    var messages: [ChatEntry] { chats[scope] ?? [] }
    var draft: String {
        get { drafts[scope] ?? "" }
        set {
            drafts[scope] = newValue
            draftVersions[scope, default: 0] += 1
            restoredEntries[scope] = nil
        }
    }
    var explanation: Response? { explanations[selected] }
    // The latest completed file question, offered for a whole-PR follow-up.
    var callerCheck: CallerCheck? {
        let entries = messages
        guard fileScope, current != nil,
              let answer = entries.lastIndex(where: { $0.message.role == "assistant" }),
              let question = entries[..<answer].last(where: { $0.message.role == "user" && $0.delivery == nil })
        else { return nil }
        return CallerCheck(entry: entries[answer].id, path: selected, question: question.message.text)
    }
    var activeMatch: DiffMatch? { matches.indices.contains(matchIndex) ? matches[matchIndex] : nil }
    private func updateMatches() {
        matches = diffMatches(search, in: rows)
        matchIndex = 0
    }
    func moveMatch(_ offset: Int) {
        guard !matches.isEmpty else { return }
        matchIndex = (matchIndex + offset + matches.count) % matches.count
    }
    func closeSearch() {
        search = ""
        searchVisible = false
    }
    func openSearch() {
        chatFocus = nil
        searchVisible = true
        searchFocus = UUID()
    }
    var aiFindings: [Finding] {
        var seen = Set<String>()
        return reviews.keys.sorted().flatMap { reviews[$0]?.findings ?? [] }
            .filter { seen.insert($0.id).inserted }
    }
    var findings: [FindingRow] { loadFailed ? [] : combinedFindings(security, aiFindings) }
    var reviewSummary: String {
        loadFailed ? "Review status unavailable until refresh succeeds" : summarizeReviews(reviews, fileCount: files.count)
    }

    func start() {
        guard !started else { return }
        started = true
        if !sourceField.isEmpty { load() }
    }

    func refresh() {
        guard !source.isEmpty, busy == nil, simulation.busy == nil else { return }
        sourceField = source
        load()
    }

    private func clearChange() {
        source = ""
        title = ""
        repo = ""
        revision = ""
        overview = ""
        selected = ""
        files = []
        comments = []
        security = nil
        vapt = nil
        reviews = [:]
        read = []
        filter = ""
        closeSearch()
        findingFilter = "All"
        chats = [:]
        lookupOperator = nil
        lookupID = nil
        drafts = [:]
        draftVersions = [:]
        restoredEntries = [:]
        explanations = [:]
        jump = nil
        fileScope = false
        reviewDialog = false
    }

    func load() {
        let value = sourceField.trimmingCharacters(in: .whitespacesAndNewlines)
        guard busy == nil, simulation.busy == nil else { return }
        guard !value.isEmpty else { error = "Enter a GitHub PR URL or an absolute repository path."; return }
        generation += 1
        pickerEpoch += 1
        let ticket = generation
        if value != source {
            acceptanceFile = nil
            clearChange()
        }
        let plan = source.hasPrefix("/") ? acceptanceFile : nil
        loadFailed = true
        security = nil
        vapt = nil
        busy = "load"
        error = nil
        callBackend(python: python, backend: backend,
                    request: Request(action: "load", source: value, acceptance_file: plan)) { [weak self] result in
            guard let self, self.generation == ticket else { return }
            self.busy = nil
            switch result {
            case .failure(let failure):
                self.error = failure.localizedDescription
                self.syncSimulation()
            case .success(let response):
                guard let files = response.files, let source = response.source else {
                    self.error = BackendError.invalid.localizedDescription
                    self.syncSimulation()
                    return
                }
                let sameRevision = self.source == source && self.revision == (response.revision ?? "")
                if self.source != source || !source.hasPrefix("/") { self.acceptanceFile = nil }
                let previousSelection = self.selected
                if !sameRevision { self.clearChange() }
                self.loadFailed = false
                self.source = source
                if self.sourceField.trimmingCharacters(in: .whitespacesAndNewlines) == value {
                    self.sourceField = source
                }
                self.title = response.title ?? source
                self.repo = response.repo ?? ""
                self.revision = response.revision ?? ""
                self.lookupID = response.lookup_id
                self.overview = response.overview ?? ""
                self.sections = response.sections ?? 1
                self.files = files
                self.comments = (response.findings ?? []).filter { $0.severity.lowercased() == "comment" }
                self.security = response.security
                self.vapt = response.vapt
                let selection = sameRevision && files.contains(where: { $0.path == previousSelection })
                    ? previousSelection : self.orderedFiles.first?.path ?? ""
                self.selected = selection
                self.syncSimulation()
            }
        }
    }

    func select(_ path: String, line: Int = 0) {
        guard files.contains(where: { $0.path == path }) else {
            error = "This reference points outside the loaded change."
            return
        }
        if !filter.isEmpty && !path.localizedCaseInsensitiveContains(filter) { filter = "" }
        selected = path
        if line > 0 { closeSearch() }
        jump = line > 0 ? Jump(line: line) : nil
        if line > 0 && !rows.contains(where: { $0.new == line }) {
            error = current?.patch.isEmpty == true
                ? "The patch is unavailable for this file."
                : "Line \(line) is outside the available patch. The comment may be out of date."
        } else {
            error = nil
        }
    }

    func move(_ offset: Int) {
        let next = orderedIndex + offset
        guard orderedFiles.indices.contains(next) else { return }
        select(orderedFiles[next].path)
    }

    func mark() {
        guard current != nil else { return }
        if read.contains(selected) { read.remove(selected) } else { read.insert(selected) }
    }

    func prepareReview(file: Bool = false) {
        reviewFile = file
        reviewDialog = true
    }

    func askAbout(_ finding: Finding) {
        guard canAsk, files.contains(where: { $0.path == finding.path && !$0.patch.isEmpty }) else { return }
        select(finding.path, line: finding.line)
        guard selected == finding.path else { return }
        fileScope = true
        tab = 2
        inspector = true
        let question = "Explain the cause, propose a fix, and suggest a test for this finding:\n\(finding.context)"
        if draft.isEmpty {
            draft = question
        } else {
            draft += "\n\n" + question
        }
        chatFocus = UUID()
    }

    func prepareCallerCheck() {
        guard chatScopeReady, let check = callerCheck else { return }
        let request = callerCheckDraft(path: check.path, question: check.question)
        fileScope = false
        tab = 2
        inspector = true
        if !draft.contains(request) {
            draft = [draft, request].filter { !$0.isEmpty }.joined(separator: "\n\n")
        }
        chatFocus = UUID()
    }

    func ask(_ action: String, fileReview: Bool = false, retry: UUID? = nil) {
        guard canAsk, action != "chat" || chatScopeReady else { return }
        let path = action == "review" ? (fileReview ? selected : "") : (action == "explain" ? selected : scope)
        guard path.isEmpty || files.contains(where: { $0.path == path }) else { return }
        let failed = retry.flatMap { id in chats[path]?.first { $0.id == id && $0.delivery == .failed } }
        if retry != nil && failed == nil { return }
        let rawDraft = drafts[path] ?? ""
        let question = action == "chat" ? (failed?.message.text ?? rawDraft.trimmingCharacters(in: .whitespacesAndNewlines)) : ""
        guard action != "chat" || !question.isEmpty else { return }
        let history = action == "chat" ? (chats[path] ?? []).filter { $0.delivery == nil }.map(\.message) : nil
        let snapshotID = action == "review" ? nil : lookupID
        let request = Request(action: action, source: source, revision: revision, path: path,
                              question: question, history: history, builder: action == "review" ? builder : nil,
                              reviewer: action == "review" ? reviewer : nil,
                              lookup_operator: action == "review" ? nil : lookupOperator,
                              lookup_id: snapshotID, lookup_files: snapshotID == nil ? nil : files)
        let ticket = generation
        var next = Activity(action: action, path: path)
        if action == "chat" {
            chats[path, default: []].removeAll {
                $0.delivery == .failed && ($0.id == retry || $0.message.text == question)
            }
            let entry = ChatEntry(message: Message(role: "user", text: question), delivery: .pending)
            chats[path, default: []].append(entry)
            next.entry = entry.id
            if retry == nil || restoredEntries[path] == retry {
                next.draft = rawDraft
                next.draftVersion = draftVersions[path, default: 0]
                drafts[path] = ""
                restoredEntries[path] = nil
            }
        }
        let id = next.id
        activity = next
        busy = action
        error = nil
        backendCall = callBackend(python: python, backend: backend, request: request, phase: { [weak self] phase in
            guard let self, self.activity?.id == id else { return }
            self.activity?.phase = phase
        }) { [weak self] result in
            guard let self, self.generation == ticket, let active = self.activity, active.id == id else { return }
            self.backendCall = nil
            self.activity = nil
            self.busy = nil
            switch result {
            case .failure(let failure):
                self.failEntry(active)
                self.error = failure.localizedDescription
            case .success(let response):
                if action != "review" { self.lookupOperator = response.lookup_operator }
                switch action {
                case "review":
                    if path.isEmpty { self.reviews = [:] }
                    self.reviews[path] = ReviewResult(verdict: response.verdict ?? "No verdict returned",
                        coverage: response.answer ?? "", findings: (response.findings ?? []).filter {
                            $0.severity.lowercased() != "comment"
                        })
                    self.tab = 0
                    self.inspector = true
                case "chat":
                    if let index = self.chats[path]?.firstIndex(where: { $0.id == active.entry }) {
                        self.chats[path]?[index].delivery = nil
                    }
                    self.chats[path, default: []].append(ChatEntry(
                        message: Message(role: "assistant", text: response.answer ?? ""),
                        citations: response.citations ?? [],
                        related: relatedMatches(response.related_lines)))
                case "explain": self.explanations[path] = response
                default: break
                }
            }
        }
    }

    private func failEntry(_ active: Activity) {
        if let entry = active.entry, let index = chats[active.path]?.firstIndex(where: { $0.id == entry }) {
            chats[active.path]?[index].delivery = .failed
            if let draft = active.draft, let version = active.draftVersion,
               draftVersions[active.path, default: 0] == version {
                drafts[active.path] = draft
                restoredEntries[active.path] = entry
            }
        }
    }

    func stopAsk() {
        guard let active = activity, ["chat", "explain"].contains(active.action) else { return }
        activity = nil
        let call = backendCall
        backendCall = nil
        busy = nil
        failEntry(active)
        error = "Stopped. Your draft and previous answers are kept."
        call?.stop()
    }

    func sourceLine(_ citation: Citation) -> String? {
        guard citation.line > 0, let file = files.first(where: { $0.path == citation.path }) else { return nil }
        let lines = selected == citation.path ? rows : parseDiff(file.patch)
        return lines.first { $0.new == citation.line }?.text
    }

    func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.begin { [weak self] response in
            guard response == .OK, let url = panel.url else { return }
            DispatchQueue.main.async {
                self?.sourceField = url.path
                self?.load()
            }
        }
    }

    func choosePlan() {
        guard canChoosePlan else { return }
        let loadedSource = source, epoch = pickerEpoch
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [.json]
        panel.begin { [weak self] response in
            guard response == .OK, let url = panel.url, url.isFileURL else { return }
            DispatchQueue.main.async {
                guard let self, self.canChoosePlan, self.source == loadedSource, self.pickerEpoch == epoch else { return }
                self.acceptanceFile = url.path
                self.load()
            }
        }
    }

    func clearPlan() {
        guard canClearPlan else { return }
        acceptanceFile = nil
        load()
    }

    func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }
}

private let accent = Color(nsColor: .controlAccentColor)
private let divider = Color(nsColor: .separatorColor)
private let canvas = Color(nsColor: .textBackgroundColor)
private let sidebar = Color(nsColor: .windowBackgroundColor)
private let mono = Font.system(size: 13, design: .monospaced)

private enum ChatReturnAction: Equatable {
    case send, newline, native, ignore

    static func resolve(keyCode: UInt16, modifiers: NSEvent.ModifierFlags, composing: Bool, repeating: Bool) -> Self {
        guard [36, 76].contains(keyCode), !composing else { return .native }
        let flags = modifiers.intersection([.command, .shift, .option, .control])
        guard flags.isEmpty || flags == .command || flags == .shift else { return .native }
        if repeating { return .ignore }
        return flags == .shift ? .newline : .send
    }
}

private final class ChatTextView: NSTextView {
    var send: (() -> Void)?
    private var deliveredFocus: UUID?
    var requestedFocus: UUID? {
        didSet { if oldValue != requestedFocus { focusWhenAttached() } }
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        focusWhenAttached()
    }

    private func focusWhenAttached() {
        // A walkthrough link can open Chat before AppKit attaches the new editor.
        guard let token = requestedFocus, token != deliveredFocus, window != nil else { return }
        RunLoop.main.perform { [weak self] in
            guard let self, self.requestedFocus == token, self.deliveredFocus != token,
                  let window = self.window, !self.isHiddenOrHasHiddenAncestor else { return }
            if window.makeFirstResponder(self) { self.deliveredFocus = token }
        }
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.contains(.command),
           ChatReturnAction.resolve(keyCode: event.keyCode, modifiers: event.modifierFlags,
                                    composing: hasMarkedText(), repeating: event.isARepeat) == .send {
            send?()
            return true
        }
        return super.performKeyEquivalent(with: event)
    }

    override func keyDown(with event: NSEvent) {
        switch ChatReturnAction.resolve(keyCode: event.keyCode, modifiers: event.modifierFlags,
                                        composing: hasMarkedText(), repeating: event.isARepeat) {
        case .send: send?()
        case .newline: insertText("\n", replacementRange: selectedRange())
        case .ignore: break
        case .native: super.keyDown(with: event)
        }
    }
}

private struct ChatEditor: NSViewRepresentable {
    @Binding var text: String
    let send: () -> Void
    let focus: UUID?

    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: ChatEditor
        init(_ parent: ChatEditor) { self.parent = parent }
        func textDidChange(_ notification: Notification) {
            if let view = notification.object as? NSTextView { parent.text = view.string }
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.borderType = .bezelBorder
        let editor = ChatTextView(frame: .zero)
        editor.isRichText = false
        editor.allowsUndo = true
        editor.font = .systemFont(ofSize: NSFont.systemFontSize)
        editor.textContainerInset = NSSize(width: 5, height: 6)
        editor.isVerticallyResizable = true
        editor.isHorizontallyResizable = false
        editor.autoresizingMask = [.width]
        editor.textContainer?.widthTracksTextView = true
        editor.setAccessibilityLabel("Ask a question")
        editor.delegate = context.coordinator
        editor.string = text
        scroll.documentView = editor
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        context.coordinator.parent = self
        guard let editor = scroll.documentView as? ChatTextView else { return }
        editor.send = send
        if !editor.hasMarkedText() && editor.string != text { editor.string = text }
        editor.requestedFocus = focus
    }
}

private struct ActivityStatus: View {
    let activity: Activity
    let stop: () -> Void

    var body: some View {
        TimelineView(.periodic(from: activity.started, by: 1)) { context in
            HStack(spacing: 6) {
                ProgressView().controlSize(.small)
                Text("\(activity.phase?.label ?? "Request active") · \(max(0, Int(context.date.timeIntervalSince(activity.started))))s")
                    .font(.caption.monospacedDigit())
                Text(verbatim: activity.path.isEmpty ? "All changes" : activity.path)
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                Spacer(minLength: 2)
                Button("Stop", action: stop).controlSize(.small)
            }
        }
    }
}

private struct CountView: View {
    let additions: Int
    let deletions: Int
    var body: some View {
        HStack(spacing: 7) {
            Text("+\(additions)").foregroundStyle(Color(nsColor: .systemGreen))
            Text("−\(deletions)").foregroundStyle(Color(nsColor: .systemRed))
        }
        .font(.system(size: 11, weight: .medium, design: .monospaced))
        .monospacedDigit()
    }
}

private struct ToolbarView: View {
    @ObservedObject var model: ReviewModel
    var body: some View {
        HStack(spacing: 9) {
            Image(systemName: "arrow.triangle.branch")
                .font(.system(size: 18, weight: .semibold))
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            TextField("GitHub PR URL, repository or source file", text: $model.sourceField)
                .textFieldStyle(.roundedBorder)
                .onSubmit { model.load() }
                .frame(minWidth: 170, idealWidth: 320, maxWidth: 480)
                .help("Open a pull request or repository. Choose Simulate for a clean checkout or source file.")
            Button("Open") { model.load() }
                .disabled(model.busy != nil || model.sourceField.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button { model.chooseFolder() } label: { Image(systemName: "folder") }
                .disabled(model.busy != nil)
                .help("Choose repository folder")
            Button { model.refresh() } label: { Image(systemName: "arrow.clockwise") }
                .disabled(model.source.isEmpty || model.busy != nil)
                .help("Refresh change")
            Spacer(minLength: 4)
            Button { model.openSimulation() } label: {
                Label("Simulate", systemImage: "play.rectangle")
            }
            .disabled(!model.canSimulate)
            .help("Simulate a pull request, a local checkout with or without changes, or a source file")
            Button { model.prepareReview() } label: {
                Label("Review", systemImage: "checkmark.shield")
            }
            .buttonStyle(.borderedProminent)
            .disabled(!model.canAsk)
            .help("Choose the review scope and operator")
            Button { model.inspector.toggle() } label: { Image(systemName: "sidebar.right") }
                .help("Toggle inspector")
        }
        .controlSize(.regular)
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(sidebar)
        .sheet(isPresented: $model.reviewDialog) { ReviewDialog(model: model) }
    }
}

private struct SimulationWorkspace: View {
    @ObservedObject var model: ReviewModel
    @ObservedObject var simulation: SimulationModel
    private var isBusy: Bool { simulation.busy != nil }
    private var canSubmit: Bool { !isBusy && simulation.info != nil && simulation.plan.validationError == nil }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if simulation.info != nil {
                Picker("View", selection: $simulation.showingResults) {
                    Text("Plan").tag(false)
                    Text("Results").tag(true)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 230)
                .padding(12)
                .disabled(isBusy)
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if let error = simulation.error {
                        Label(error, systemImage: "exclamationmark.triangle")
                            .foregroundStyle(.orange)
                            .textSelection(.enabled)
                    }
                    if simulation.info == nil {
                        if !isBusy {
                            Text("The local plan could not be loaded.")
                            Button("Try again") { simulation.open() }
                        }
                    } else if simulation.showingResults {
                        if let report = simulation.report {
                            results(report)
                        } else {
                            emptyResults
                        }
                    } else {
                        planEditor
                    }
                }
                .frame(maxWidth: 760, alignment: .leading)
                .padding(20)
                .frame(maxWidth: .infinity, alignment: .top)
            }
            .id(simulation.showingResults)
            Divider()
            footer
        }
        .frame(minWidth: 620, idealWidth: 760, maxWidth: .infinity,
               minHeight: 460, idealHeight: 660, maxHeight: .infinity)
        .interactiveDismissDisabled(isBusy)
        .onDisappear { if isBusy { simulation.cancel() } }
        .confirmationDialog(simulation.confirmation == "simulation_forget"
                            ? "Reset saved defaults and keep the current plan?" : "Replace the current plan?",
                            isPresented: $simulation.confirming) {
            Button(simulation.confirmation == "simulation_forget" ? "Reset global defaults" : "Replace settings",
                   role: simulation.confirmation == "simulation_forget" ? .destructive : nil) {
                if let action = simulation.confirmation { perform(action) }
            }
            Button("Cancel", role: .cancel) { }
        }
    }

    private var header: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Simulate user journeys").font(.title2.weight(.semibold))
                if let info = simulation.info {
                    Text(info.title).font(.headline)
                    Text(info.scope).font(.callout).foregroundStyle(.secondary)
                } else {
                    Text(simulation.context?.source ?? "").font(.callout).foregroundStyle(.secondary)
                }
            }
            .lineLimit(2)
            .textSelection(.enabled)
            Spacer()
            Button("Close") { model.simulationDialog = false }
                .disabled(isBusy)
                .keyboardShortcut(.cancelAction)
        }
        .padding(20)
    }

    private var planEditor: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack {
                Text("Run settings").font(.headline)
                Spacer()
                Button("Suggest personas and scenarios with AI") { replace("simulation_suggest") }
                    .disabled(!canSubmit)
            }
            HStack(alignment: .top, spacing: 20) {
                SimulationNumber(label: "Agents", value: $simulation.plan.agents, range: 1...16)
                SimulationNumber(label: "Real minutes", value: $simulation.plan.minutes, range: 1...60)
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 5) {
                        Text("Time ratio (×)").font(.callout.weight(.medium))
                        Button { simulation.ratioHelp.toggle() } label: {
                            Image(systemName: "info.circle")
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Explain time ratio")
                        .popover(isPresented: $simulation.ratioHelp) {
                            Text("A higher ratio covers more simulated time and skips detail. A lower ratio explores fewer interactions in more detail. Model speed stays the same.")
                                .font(.callout)
                                .padding(16)
                                .frame(width: 280)
                        }
                    }
                    SimulationNumber(label: "Simulated minutes per real minute", value: $simulation.plan.ratio, range: 1...1440,
                                     showLabel: false)
                }
            }
            Text("\(simulation.plan.hoursPerAgent.formatted(.number.precision(.fractionLength(0...2)))) simulated hours per agent · \(max(simulation.plan.agents, simulation.plan.personas.count * simulation.plan.scenarios.count)) journeys")
                .font(.callout.weight(.medium))
                .foregroundStyle(.secondary)
            Text("Agents share one time limit. Up to two run at once. Extra agents repeat journeys independently and may increase cost. The run can finish early.")
                .font(.callout).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Divider()
            SimulationCases(title: "Personas", cases: $simulation.plan.personas)
            Divider()
            SimulationCases(title: "Scenarios", cases: $simulation.plan.scenarios)
            if let validation = simulation.plan.validationError {
                Text(validation).font(.callout).foregroundStyle(.orange)
            }
            Divider()
            Text("Plan templates").font(.headline)
            HStack {
                Button("Reset to generated plan") { replace("reset") }
                    .disabled(!simulation.edited)
                Button("Reload generated plan") { replace("reload") }
            }
            HStack {
                Button("Load global defaults") { replace("simulation_global") }
                Button("Save as global defaults") { simulation.request("simulation_save") }
                    .disabled(!canSubmit)
            }
            Text("Global defaults are private to this machine and include your edited text across projects.")
                .font(.caption).foregroundStyle(.secondary)
            if simulation.saved {
                Button("Reset global defaults") { replace("simulation_forget") }
            }

        }
        .disabled(isBusy)
    }

    private var footer: some View {
        VStack(alignment: .trailing, spacing: 8) {
            if simulation.busy == nil && simulation.info != nil {
                Text("Suggest and Run send code and your plan to the configured AOPS operator.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            HStack {
                if let busy = simulation.busy {
                    ProgressView().controlSize(.small)
                    Text(busy == "simulation_run" ? "Simulation running" : "Request in progress")
                        .font(.callout)
                    Spacer()
                    Button("Stop") { simulation.stop() }
                } else {
                    if simulation.showingResults {
                        Button("Edit plan") { simulation.showingResults = false }
                    }
                    Spacer()
                    Button("Run simulation") { simulation.request("simulation_run") }
                        .buttonStyle(.borderedProminent)
                        .disabled(!canSubmit)
                }
            }
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 14)
    }

    private func replace(_ action: String) {
        if action == "simulation_forget" || simulation.edited {
            simulation.confirmation = action
            simulation.confirming = true
        } else {
            perform(action)
        }
    }

    private func perform(_ action: String) {
        if action == "reset" { simulation.resetPlan() }
        else if action == "reload" { simulation.request("simulation_plan", fresh: true) }
        else { simulation.request(action) }
    }

    private var emptyResults: some View {
        VStack(spacing: 12) {
            ContentUnavailableView {
                Label("No results yet", systemImage: "list.bullet.clipboard")
            } description: {
                Text(simulation.busy == "simulation_run"
                     ? "Results appear here when the simulation finishes."
                     : "Review the plan, then run a simulation to see predicted user journeys here.")
            }
            if let validation = simulation.plan.validationError {
                Text(validation).font(.callout).foregroundStyle(.orange)
            }
        }
        .frame(maxWidth: .infinity)
    }

    private func results(_ report: SimulationReport) -> some View {
        let issues = report.journeys.filter { !$0.issue.isEmpty }
        let benefits = report.journeys.filter { !$0.benefit.isEmpty }
        let comparison = simulation.info?.comparison == true
        let neutral = report.journeys.filter { $0.issue.isEmpty && $0.benefit.isEmpty }
        let displayed = [report.journeys, issues, benefits, neutral][simulation.outcomeFilter]
        return VStack(alignment: .leading, spacing: 14) {
            Text("Simulation results").font(.title3.weight(.semibold))
            Text("AI predictions from code. Verify each effect with the suggested test.")
                .font(.callout).foregroundStyle(.secondary)
            if !simulation.reportIsCurrent {
                Label("The plan has changed since this run. Run again to use the current settings.",
                      systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.orange)
            }
            if let plan = simulation.reportPlan {
                DisclosureGroup("Settings used for this run") {
                    Text("\(plan.agents) agents · \(plan.minutes) real minutes · \(plan.ratio)× time ratio")
                    Text("Personas: " + plan.personas.map(\.name).joined(separator: ", "))
                    Text("Scenarios: " + plan.scenarios.map(\.name).joined(separator: ", "))
                }
                .font(.callout)
            }
            Text("\(report.completed)/\(report.expected) journeys completed · \(report.elapsed_seconds.formatted(.number.precision(.fractionLength(1)))) s elapsed")
                .font(.callout.weight(.medium))
            if report.completed < report.expected || !report.gaps.isEmpty {
                Text("Partial coverage").font(.headline).foregroundStyle(.orange)
                ForEach(Array(report.gaps.enumerated()), id: \.offset) { _, gap in
                    Text(gap).font(.callout).textSelection(.enabled)
                }
            }
            Text("Filter journeys by predicted outcome").font(.headline)
            Picker("Filter journeys", selection: $simulation.outcomeFilter) {
                Text("All (\(report.journeys.count))").tag(0)
                Text("Possible issues (\(issues.count))").tag(1)
                Text("\(comparison ? "Benefits" : "Strengths") (\(benefits.count))").tag(2)
                Text("Neither (\(neutral.count))").tag(3)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            if displayed.isEmpty {
                Text(report.journeys.isEmpty ? "No supported journeys. Check the gaps above and retry." :
                     "No journeys match this filter.").foregroundStyle(.secondary)
            }
            ForEach(displayed, id: \.self) { journey in
                journeyCard(journey, comparison: comparison)
            }
        }
    }

    private func journeyCard(_ journey: SimulationJourney, comparison: Bool) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Agent \(journey.agent) · \(journey.persona) · \(journey.scenario)")
                .font(.headline)
            if journey.issue.isEmpty && journey.benefit.isEmpty {
                Text("No issue or benefit predicted").font(.caption).foregroundStyle(.secondary)
            }
            ForEach(Array(journey.steps.enumerated()), id: \.offset) { index, step in
                Text("\(index + 1). \(step)")
            }
            if comparison && !journey.before.isEmpty {
                Text("Before").font(.caption.weight(.semibold))
                Text(journey.before)
            }
            Text(comparison ? "After" : "Current behavior").font(.caption.weight(.semibold))
            Text(journey.after)
            if !journey.issue.isEmpty {
                Text(comparison ? "Possible issue" : "Possible issue in current behavior")
                    .font(.caption.weight(.semibold)).foregroundStyle(.orange)
                Text(journey.issue)
            }
            if !journey.benefit.isEmpty {
                Text(comparison ? "Benefit" : "Possible strength")
                    .font(.caption.weight(.semibold)).foregroundStyle(Color(nsColor: .systemGreen))
                Text(journey.benefit)
            }
            if !journey.severity.isEmpty {
                Text("Severity: \(journey.severity)").font(.caption).foregroundStyle(.secondary)
            }
            if !journey.test.isEmpty {
                Text("Suggested test").font(.caption.weight(.semibold))
                Text(journey.test)
            }
            if !journey.path.isEmpty {
                let location = journey.line > 0 ? "\(journey.path):\(journey.line)" : journey.path
                if model.simulationLocation(journey) {
                    Button(location) { model.openSimulationLocation(journey) }.buttonStyle(.link)
                } else {
                    Text(location).font(.system(.caption, design: .monospaced)).foregroundStyle(.secondary)
                }
            }
        }
        .textSelection(.enabled)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
    }
}

private struct SimulationNumber: View {
    let label: String
    @Binding var value: Int
    let range: ClosedRange<Int>
    var showLabel = true

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if showLabel { Text(label).font(.callout.weight(.medium)) }
            HStack(spacing: 5) {
                TextField(label, text: Binding(
                    get: { value > 0 ? String(value) : "" },
                    set: { value = Int($0) ?? 0 }
                ))
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 56)
                    .accessibilityLabel(label)
                Stepper(label, value: $value, in: range)
                    .labelsHidden()
                    .fixedSize()
                    .accessibilityLabel(label)
            }
        }
    }
}

private struct SimulationCases: View {
    let title: String
    @Binding var cases: [SimulationCase]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(title).font(.headline)
                Spacer()
                Button("Add") { cases.append(SimulationCase(name: "", goal: "")) }
                    .disabled(cases.count >= 8)
                    .accessibilityLabel("Add to \(title.lowercased())")
            }
            ForEach(cases.indices, id: \.self) { index in
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        TextField("Name", text: field(index, \.name))
                            .textFieldStyle(.roundedBorder)
                        Button("Remove") { cases.remove(at: index) }
                            .disabled(cases.count <= 1)
                            .accessibilityLabel("Remove \(title.lowercased()) entry \(index + 1)")
                    }
                    TextField("Goal", text: field(index, \.goal))
                        .textFieldStyle(.roundedBorder)
                }
            }
        }
    }

    private func field(_ index: Int, _ key: WritableKeyPath<SimulationCase, String>) -> Binding<String> {
        Binding(
            get: { cases.indices.contains(index) ? cases[index][keyPath: key] : "" },
            set: { value in
                if cases.indices.contains(index) { cases[index][keyPath: key] = value }
            }
        )
    }
}

private struct ReviewDialog: View {
    @ObservedObject var model: ReviewModel
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Review change").font(.title2.weight(.semibold))
            Text("The selected code will be sent to the configured AOPS review operator. Nothing is posted to GitHub.")
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Picker("Scope", selection: $model.reviewFile) {
                Text("All changes").tag(false)
                Text("Current file").tag(true)
            }
            .pickerStyle(.segmented)
            if model.reviewFile {
                Text(model.selected.isEmpty ? "No file selected" : model.selected)
                    .font(.system(.callout, design: .monospaced))
                    .textSelection(.enabled)
            }
            Picker("Builder", selection: $model.builder) {
                Text("Codex").tag("codex")
                Text("Claude").tag("claude")
                Text("Antigravity").tag("antigravity")
                Text("Human").tag("human")
            }
            Picker("Preferred reviewer", selection: $model.reviewer) {
                Text("Automatic").tag("")
                Text("Codex").tag("codex")
                Text("Claude").tag("claude")
                Text("Antigravity").tag("antigravity")
            }
            if !model.reviewFile && model.sections > 1 {
                Text("This review uses \(model.sections) independent sections. Cross-section behavior may be missed.")
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text(model.builder == model.reviewer ? "Choose a reviewer other than the builder." :
                 "AOPS may fall back to another independent reviewer.")
                .font(.caption)
                .foregroundStyle(.secondary)
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { model.reviewDialog = false }
                    .keyboardShortcut(.cancelAction)
                Button("Send for review") {
                    let file = model.reviewFile
                    model.reviewDialog = false
                    model.ask("review", fileReview: file)
                }
                .keyboardShortcut(.defaultAction)
                .buttonStyle(.borderedProminent)
                .disabled(!model.canAsk || model.builder == model.reviewer || (model.reviewFile && model.current == nil))
            }
        }
        .padding(24)
        .frame(width: 420)
    }
}

private struct FileSidebar: View {
    @ObservedObject var model: ReviewModel
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 7) {
                Text(model.repo.isEmpty ? "Change" : model.repo)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                Text(model.title.isEmpty ? "No change loaded" : model.title)
                    .font(.system(size: 16, weight: .semibold))
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                    .help(model.title)
                    .accessibilityLabel(model.title)
                if !model.source.isEmpty {
                    HStack {
                        CountView(additions: model.additions, deletions: model.deletions)
                        Spacer(minLength: 0)
                        Text("\(model.read.count)/\(model.files.count) read")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .monospacedDigit()
                    }
                    ProgressView(value: Double(model.read.count), total: Double(max(1, model.files.count)))
                        .tint(accent)
                }
                TextField("Filter files", text: $model.filter)
                    .textFieldStyle(.roundedBorder)
                    .disabled(model.source.isEmpty)
            }
            .padding(14)
            Divider()
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 2) {
                        ForEach(groups.indices, id: \.self) { group in
                            let files = model.filtered.filter { model.groupIndex($0) == group }
                            if !files.isEmpty {
                                HStack {
                                    Text(groups[group]).font(.caption.weight(.semibold))
                                    Spacer()
                                    Text("\(files.count)").font(.caption.monospacedDigit())
                                }
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, 10)
                                .padding(.top, 10)
                                .padding(.bottom, 3)
                                ForEach(files) { file in
                                    fileRow(file).id(file.path)
                                }
                            }
                        }
                        if model.filtered.isEmpty && !model.filter.isEmpty {
                            Text("No files match this filter.")
                                .font(.caption).foregroundStyle(.secondary).padding(10)
                            Button("Clear filter") { model.filter = "" }.padding(.horizontal, 10)
                        }
                    }
                    .padding(6)
                }
                .onChange(of: model.selected, initial: true) { _, path in
                    if !path.isEmpty { proxy.scrollTo(path, anchor: .center) }
                }
                .onChange(of: model.jump) { _, _ in
                    if !model.selected.isEmpty { proxy.scrollTo(model.selected, anchor: .center) }
                }
            }
        }
        .background(sidebar)
        .frame(minWidth: 195, idealWidth: 230, maxWidth: 330)
    }

    private func fileRow(_ file: ReviewFile) -> some View {
        Button { model.select(file.path) } label: {
            HStack(alignment: .top, spacing: 7) {
                Image(systemName: model.read.contains(file.path) ? "checkmark.circle.fill" : "doc.text")
                    .font(.system(size: 12))
                    .foregroundStyle(model.read.contains(file.path) ? accent : Color.secondary)
                    .frame(width: 15)
                VStack(alignment: .leading, spacing: 2) {
                    Text(file.name)
                        .font(.system(size: 13, weight: model.selected == file.path ? .semibold : .medium))
                        .lineLimit(1)
                    if !file.folder.isEmpty {
                        Text(file.folder)
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(model.selected == file.path ? accent.opacity(0.15) : Color.clear)
            .clipShape(RoundedRectangle(cornerRadius: 5))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(file.path)
        .accessibilityLabel(file.path)
    }
}

private struct DiffRow: View {
    let line: DiffLine
    let width: CGFloat
    let highlighted: Bool
    let wrap: Bool
    let matches: [DiffMatch]
    let active: DiffMatch?
    private var tone: Color {
        switch line.kind {
        case .added: return Color(nsColor: .systemGreen)
        case .removed: return Color(nsColor: .systemRed)
        default: return .secondary
        }
    }
    private var fill: Color {
        if highlighted { return accent.opacity(0.24) }
        switch line.kind {
        case .added, .removed: return tone.opacity(0.11)
        case .header: return accent.opacity(0.08)
        default: return .clear
        }
    }
    private var sourceText: Text {
        let source = (line.text.isEmpty ? " " : line.text) as NSString
        var result = Text("")
        var position = 0
        for match in matches {
            let range = match.range
            if range.location > position {
                result = result + Text(verbatim: source.substring(with: NSRange(location: position, length: range.location - position)))
            }
            let text = Text(verbatim: source.substring(with: range))
            result = result + (match == active ? text.bold().foregroundColor(.orange).underline() : text.foregroundColor(.orange).underline())
            position = NSMaxRange(range)
        }
        if position < source.length { result = result + Text(verbatim: source.substring(from: position)) }
        return result
    }
    var body: some View {
        HStack(alignment: .top, spacing: 0) {
            Text(line.old.map(String.init) ?? "").frame(width: 38, alignment: .trailing)
            Text(line.new.map(String.init) ?? "").frame(width: 38, alignment: .trailing)
            Text(line.sign).foregroundStyle(tone).frame(width: 20)
            sourceText
                .foregroundStyle(line.kind == .header ? accent : Color.primary)
                .fixedSize(horizontal: !wrap, vertical: true)
                .frame(maxWidth: wrap ? .infinity : nil, alignment: .leading)
                .padding(.trailing, 16)
        }
        .font(mono)
        .foregroundStyle(.secondary)
        .frame(minWidth: width, alignment: .leading)
        .padding(.vertical, 2)
        .background(fill)
        .overlay(alignment: .leading) {
            if highlighted { Rectangle().fill(accent).frame(width: 3) }
        }
        .textSelection(.enabled)
    }
}

private struct DiffPane: View {
    @ObservedObject var model: ReviewModel
    @FocusState private var searchFocused: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let file = model.current {
                HStack(spacing: 8) {
                    Image(systemName: "doc.text").foregroundStyle(.secondary)
                    Text(file.path)
                        .font(.system(size: 13, weight: .semibold, design: .monospaced))
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .textSelection(.enabled)
                        .help(file.path)
                    Spacer(minLength: 2)
                    Toggle("Wrap", isOn: $model.wrapLines)
                        .toggleStyle(.checkbox)
                        .help("Wrap long source lines")
                    Button { model.openSearch() } label: {
                        Image(systemName: "magnifyingglass")
                    }
                    .help("Find in this diff")
                    Button { model.mark() } label: {
                        Label(model.read.contains(file.path) ? "Read" : "Mark read",
                              systemImage: model.read.contains(file.path) ? "checkmark.circle.fill" : "checkmark.circle")
                    }
                    .tint(model.read.contains(file.path) ? accent : nil)
                    .help("Toggle read status")
                }
                .padding(10)
                .background(sidebar)
                .onChange(of: model.searchFocus) { _, _ in searchFocused = true }
                if let revisions = githubRevisions(source: model.source, revision: model.revision) {
                    Text("Head " + revisions.head + " · Base " + revisions.base)
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                        .padding(.horizontal, 10)
                        .padding(.bottom, 6)
                }
                if model.searchVisible {
                    HStack(spacing: 6) {
                        TextField("Find in diff", text: $model.search)
                            .textFieldStyle(.roundedBorder)
                            .focused($searchFocused)
                            .onSubmit {
                                model.moveMatch(1)
                                searchFocused = true
                            }
                            .onExitCommand { model.closeSearch() }
                        Text(model.matches.isEmpty ? "0 matches" : "\(model.matchIndex + 1) of \(model.matches.count)")
                            .font(.caption.monospacedDigit())
                        Button { model.moveMatch(-1) } label: { Image(systemName: "chevron.up") }
                            .disabled(model.matches.isEmpty).help("Previous match")
                        Button { model.moveMatch(1) } label: { Image(systemName: "chevron.down") }
                            .disabled(model.matches.isEmpty).help("Next match")
                        Button { model.closeSearch() } label: { Image(systemName: "xmark") }
                            .help("Close find")
                    }
                    .padding(8)
                    .onAppear { searchFocused = true }
                }
                Divider()
                if file.patch.isEmpty {
                    ContentUnavailableView("Patch unavailable", systemImage: "doc.questionmark",
                        description: Text("This file may be binary, sensitive, or missing its patch. Inspect it in the original change."))
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    GeometryReader { geometry in
                        ScrollViewReader { proxy in
                            let rows = model.rows
                            let matches = Dictionary(grouping: model.matches, by: \.row)
                            ScrollView(model.wrapLines ? [.vertical] : [.horizontal, .vertical]) {
                                LazyVStack(alignment: .leading, spacing: 0) {
                                    ForEach(rows) { line in
                                        DiffRow(line: line, width: geometry.size.width,
                                                highlighted: (model.jump != nil && line.new == model.jump?.line) || model.activeMatch?.row == line.id,
                                                wrap: model.wrapLines, matches: matches[line.id] ?? [], active: model.activeMatch)
                                            .id(line.id)
                                    }
                                }
                                .frame(minWidth: geometry.size.width, alignment: .leading)
                            }
                            .id(file.path)
                            .onChange(of: model.jump, initial: true) { _, jump in
                                if let jump, let row = rows.first(where: { $0.new == jump.line }) {
                                    DispatchQueue.main.async { proxy.scrollTo(row.id, anchor: .center) }
                                }
                            }
                            .onChange(of: model.activeMatch) { _, match in
                                if let match { proxy.scrollTo(match.row, anchor: .center) }
                            }
                            .onChange(of: model.searchVisible) { _, visible in
                                if visible { searchFocused = true }
                            }
                        }
                    }
                }
            } else {
                ContentUnavailableView("Open a change", systemImage: "arrow.triangle.branch",
                    description: Text("Enter a GitHub PR URL or choose a local repository."))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(canvas)
        .frame(minWidth: 350, maxWidth: .infinity, maxHeight: .infinity)
    }
}

private struct InspectorView: View {
    @ObservedObject var model: ReviewModel
    private let tabs = ["Findings", "Walkthrough", "Chat"]

    var body: some View {
        VStack(spacing: 0) {
            Picker("Inspector", selection: $model.tab) {
                ForEach(tabs.indices, id: \.self) { index in Text(tabs[index]).tag(index) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .padding(10)
            Divider()
            if model.source.isEmpty {
                ContentUnavailableView("No change loaded", systemImage: "sidebar.right")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if model.tab == 0 {
                findings
            } else if model.tab == 1 {
                walkthrough
            } else {
                chat
            }
        }
        .background(sidebar)
        .frame(minWidth: 275, idealWidth: 330, maxWidth: 460)
    }

    private var findings: some View {
        let rows = model.findings
        let kinds = ["All", "Security", "Functional"]
        let visible = rows.filter { model.findingFilter == "All" || $0.kind == model.findingFilter }
        return ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                Text("Release checks").font(.headline)
                Text(model.security?.summary ?? "Local checks incomplete. Refresh to retry.")
                    .font(.callout)
                Text(model.vapt?.summary ?? "VAPT unknown")
                    .font(.callout)
                Text("Checks cover visible patches. AI review cannot approve a release.")
                    .font(.caption).foregroundStyle(.secondary)
                Text(model.reviewSummary).font(.callout)
                if !model.loadFailed && !model.reviews.isEmpty {
                    DisclosureGroup("Review scopes and coverage") {
                        VStack(alignment: .leading, spacing: 8) {
                            ForEach(model.reviews.keys.sorted(), id: \.self) { scope in
                                if let result = model.reviews[scope] {
                                    Text((scope.isEmpty ? "All changes" : scope) + " · " + result.label)
                                        .font(.caption.weight(.semibold))
                                    if !result.coverage.isEmpty {
                                        Text(result.coverage).font(.callout).textSelection(.enabled)
                                    }
                                }
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .font(.callout)
                }
                if model.source.hasPrefix("/") {
                    HStack {
                        Button("Choose plan") { model.choosePlan() }
                            .disabled(!model.canChoosePlan)
                        Button("Clear") { model.clearPlan() }
                            .disabled(!model.canClearPlan)
                    }
                    .controlSize(.small)
                    if model.acceptanceFile != nil {
                        Text("Local plan selected").font(.caption).foregroundStyle(.secondary)
                    }
                }
                Button("Review this file") { model.prepareReview(file: true) }
                    .controlSize(.small)
                    .disabled(!model.canAsk || model.current == nil)
                Divider()
                Text(model.loadFailed ? "Findings" : "Findings (\(rows.count))").font(.headline)
                if !model.loadFailed {
                    Picker("Finding type", selection: $model.findingFilter) {
                        ForEach(kinds, id: \.self) { kind in
                            let count = kind == "All" ? rows.count : rows.filter { $0.kind == kind }.count
                            Text("\(kind) (\(count))").tag(kind)
                        }
                    }
                    .labelsHidden()
                    .accessibilityLabel("Finding type")
                    .pickerStyle(.segmented)
                    .controlSize(.small)
                }
                if visible.isEmpty {
                    Text(model.loadFailed ? "Findings unavailable until refresh succeeds." :
                         rows.isEmpty ? "No findings returned." : "No findings match this filter.")
                        .foregroundStyle(.secondary).font(.callout)
                }
                ForEach(visible) { row in
                    findingCard(row.finding, row: row)
                    Divider()
                }
                if model.loadFailed && !model.comments.isEmpty {
                    Text("Comments from the previous load").font(.caption).foregroundStyle(.secondary)
                }
                findingSection("GitHub comments", model.comments, empty: "No comments returned for this change.")
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(14)
        }
    }

    @ViewBuilder
    private func findingSection(_ title: String, _ items: [Finding], empty: String) -> some View {
        Text("\(title) (\(items.count))").font(.callout.weight(.semibold))
        if items.isEmpty {
            Text(empty).foregroundStyle(.secondary).font(.callout)
        }
        ForEach(items) { finding in
            findingCard(finding)
            Divider()
        }
    }

    private func findingCard(_ finding: Finding, row: FindingRow? = nil) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            if let row {
                Text([severityLabel(finding.severity), row.kind, row.code].compactMap { $0 }.joined(separator: " · "))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(severityColor(finding.severity))
                Text(row.source).font(.caption).foregroundStyle(.secondary)
            } else {
                Text("GitHub comment").font(.caption.weight(.semibold))
            }
            Button {
                model.select(finding.path, line: finding.line)
            } label: {
                Text(finding.line > 0 ? "\(finding.path):\(finding.line)" : finding.path)
                    .font(.system(.caption, design: .monospaced))
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .buttonStyle(.link)
            if finding.line == 0 {
                Text("No current line available")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Text(finding.body)
                .font(.callout)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            if let suggestion = finding.suggestion {
                Text("Suggested change").font(.caption.weight(.semibold))
                VStack(alignment: .leading, spacing: 0) {
                    codeLine(suggestion.original, color: .red, sign: "−")
                    codeLine(suggestion.code, color: .green, sign: "+")
                }
                .clipShape(RoundedRectangle(cornerRadius: 6))
                Button("Copy code") { model.copy(suggestion.code) }
                    .controlSize(.small)
                Text("How to test").font(.caption.weight(.semibold))
                Text(suggestion.test).font(.callout).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            } else if let fix = finding.fix, !fix.isEmpty {
                Text("Suggested fix and test").font(.caption.weight(.semibold))
                Text(fix).font(.callout).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Copy fix and test") { model.copy(fix) }.controlSize(.small)
            }
            HStack {
                Button("Copy context") {
                    let location = finding.line > 0 ? "\(finding.path):\(finding.line)" : finding.path
                    model.copy("\(location)\n\(finding.context)")
                }
                Button("Ask about this") { model.askAbout(finding) }
                    .disabled(!model.canAsk || !model.files.contains { $0.path == finding.path && !$0.patch.isEmpty })
            }
            .controlSize(.small)
        }
    }

    private func codeLine(_ value: String, color: Color, sign: String) -> some View {
        HStack(alignment: .top, spacing: 5) {
            Text(sign).foregroundStyle(color)
            Text(verbatim: value).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
        .font(.system(.caption, design: .monospaced))
        .padding(6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(color.opacity(0.12))
    }

    private func severityColor(_ severity: String) -> Color {
        switch priority(severity) {
        case 0: return Color(nsColor: .systemRed)
        case 1: return Color(nsColor: .systemOrange)
        default: return .secondary
        }
    }

    private struct WalkthroughIdentity: Hashable {
        let path: String
        let revision: String
        let answer: String?
        let citations: [Citation]?
    }

    private var walkthrough: some View {
        VStack(alignment: .leading, spacing: 0) {
            walkthroughContent
                .id(WalkthroughIdentity(path: model.selected, revision: model.revision,
                                        answer: model.explanation?.answer, citations: model.explanation?.citations))
            if let file = model.current {
                Divider()
                VStack(alignment: .leading, spacing: 8) {
                    if let related = file.related, !related.isEmpty {
                        Button("Trace across files in Chat") {
                            model.fileScope = false
                            model.tab = 2
                            let files = ([file.path] + related.prefix(3)).joined(separator: ", ")
                            let question = "Trace one user action through " + files
                                + ". Explain what changed, where it can fail and one test to check. Separate tested behavior from assumptions."
                            model.draft = [model.draft, question].filter { !$0.isEmpty }.joined(separator: "\n\n")
                            model.chatFocus = UUID()
                        }
                        .buttonStyle(.link)
                        .disabled(!model.canAsk)
                        .help("Prepare a question about the related files. Review it before sending.")
                    }
                    Text("Sends relevant excerpts from this file to your AOPS operator.")
                        .font(.caption).foregroundStyle(.secondary)
                    Button(model.explanation == nil ? "Dive deeper" : "Refresh explanation") { model.ask("explain") }
                        .disabled(!model.canAsk || file.patch.isEmpty)
                    if let activity = model.activity, activity.action == "explain", activity.path == file.path {
                        ActivityStatus(activity: activity, stop: model.stopAsk)
                    }
                }
                .padding(14)
            }
        }
    }

    private var walkthroughContent: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if !model.overview.isEmpty {
                    Text("Change overview").font(.callout.weight(.semibold))
                    Text(model.overview)
                        .font(.callout)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                    Divider()
                }
                if let file = model.current {
                    Text("Step \(model.orderedIndex + 1) of \(model.files.count)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Text(verbatim: file.path)
                        .font(.system(.callout, design: .monospaced).weight(.medium))
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                    CountView(additions: file.additions, deletions: file.deletions)
                    Text(file.summary.isEmpty ? "No summary was provided for this file." : file.summary)
                        .font(.callout)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                    if let points = file.landmarks, !points.isEmpty {
                        Text("Jump to code").font(.callout.weight(.semibold))
                        ForEach(points, id: \.line) { point in
                            Button(point.name + " · L" + String(point.line)) {
                                model.select(file.path, line: point.line)
                            }
                            .buttonStyle(.link)
                        }
                    }
                    if let cases = file.cases, !cases.isEmpty {
                        Text("Scenarios in related tests").font(.callout.weight(.semibold))
                        ForEach(Array(cases.enumerated()), id: \.offset) { _, scenario in
                            if let test = scenario.path {
                                Button(scenario.name) { model.select(test, line: scenario.line) }
                                    .buttonStyle(.link)
                                    .multilineTextAlignment(.leading)
                                    .help(test + ":" + String(scenario.line))
                            }
                        }
                    }
                    if let related = file.related, !related.isEmpty {
                        Text("Related files").font(.callout.weight(.semibold))
                        ForEach(related, id: \.self) { path in
                            Button(path) { model.select(path) }
                                .buttonStyle(.link)
                                .disabled(!model.files.contains { $0.path == path })
                        }
                    }
                    HStack {
                        Button("Previous") { model.move(-1) }
                            .disabled(model.orderedIndex == 0)
                        Button("Next") { model.move(1) }
                            .disabled(model.orderedIndex + 1 >= model.files.count)
                    }
                    Button(model.read.contains(file.path) ? "Mark unread" : "Mark read") { model.mark() }
                    if let explanation = model.explanation {
                        Divider()
                        Text(verbatim: explanation.answer ?? "")
                            .font(.callout)
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                        citations(explanation.citations ?? [])
                    }
                } else {
                    Text("This change has no files.").foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(14)
        }
    }

    private func citations(_ links: [Citation]) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(Array(links.enumerated()), id: \.offset) { _, link in
                if link.line > 0 && model.files.contains(where: { $0.path == link.path }) {
                    Button { model.select(link.path, line: link.line) } label: {
                        Text(verbatim: link.path + ":" + String(link.line))
                    }
                    .buttonStyle(.link)
                    .font(.system(.caption, design: .monospaced))
                    .help(model.sourceLine(link) ?? "Line outside the available patch")
                }
            }
        }
    }

    private func related(_ matches: [RelatedLine]) -> some View {
        DisclosureGroup("Related code and tests") {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(matches, id: \.self) { match in
                    let label = VStack(alignment: .leading, spacing: 1) {
                        Text(verbatim: match.name)
                        Text(verbatim: match.path + ":" + String(match.line))
                            .font(.system(.caption2, design: .monospaced))
                            .foregroundStyle(.secondary)
                    }
                    .multilineTextAlignment(.leading)
                    if model.files.contains(where: { $0.path == match.path }) {
                        Button { model.select(match.path, line: match.line) } label: { label }
                            .buttonStyle(.link)
                            .help("Open line \(match.line)")
                    } else {
                        label.help("This match is outside the loaded change.")
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 4)
        }
        .font(.caption)
        .foregroundStyle(.secondary)
    }

    private var chat: some View {
        VStack(alignment: .leading, spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        let callerCheck = model.callerCheck
                        if model.messages.isEmpty {
                            Text(model.fileScope ? "Ask about this file." : "Ask about the whole PR.")
                                .foregroundStyle(.secondary)
                            Button("What changed and where do I start?") {
                                model.draft = "What changed and where do I start?"
                                model.chatFocus = UUID()
                            }
                            .buttonStyle(.link)
                        }
                        ForEach(model.messages) { entry in
                            VStack(alignment: .leading, spacing: 5) {
                                Text(entry.message.role == "user" ? "You" : "Operator")
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(.secondary)
                                Text(verbatim: entry.message.text)
                                    .font(.callout)
                                    .textSelection(.enabled)
                                    .fixedSize(horizontal: false, vertical: true)
                                citations(entry.citations)
                                if !entry.related.isEmpty { related(entry.related) }
                                if callerCheck?.entry == entry.id {
                                    Button("Check callers and tests") { model.prepareCallerCheck() }
                                        .buttonStyle(.link)
                                        .controlSize(.small)
                                        .disabled(!model.chatScopeReady)
                                        .help("Prepares an unsent draft in All changes chat with this file and question. Review it, then send to check callers and tests across the PR.")
                                }
                                if entry.delivery == .failed {
                                    Text("Request did not complete.").font(.caption).foregroundStyle(.secondary)
                                    Button("Retry") { model.ask("chat", retry: entry.id) }
                                        .controlSize(.small).disabled(!model.chatScopeReady)
                                }
                            }
                            .id(entry.id)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(14)
                }
                .onChange(of: model.messages.last?.id, initial: true) { _, id in
                    if let id { proxy.scrollTo(id, anchor: .bottom) }
                }
                .onChange(of: model.scope) { _, _ in
                    if let id = model.messages.last?.id { proxy.scrollTo(id, anchor: .bottom) }
                }
            }
            Divider()
            VStack(alignment: .leading, spacing: 8) {
                Picker("Scope", selection: $model.fileScope) {
                    Text("All changes").tag(false)
                    Text("Current file").tag(true)
                }
                .pickerStyle(.segmented)
                if model.fileScope {
                    Text(model.selected)
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
                Text(model.fileScope
                     ? "Sends relevant excerpts from this file to your AOPS operator."
                     : "Sends relevant excerpts from this change to your AOPS operator.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                if let activity = model.activity, activity.action == "chat", activity.path == model.scope {
                    ActivityStatus(activity: activity, stop: model.stopAsk)
                }
                ChatEditor(text: Binding(get: { model.draft }, set: { model.draft = $0 }),
                           send: { model.ask("chat") }, focus: model.chatFocus)
                    .id(model.scope)
                    .frame(height: 85)
                HStack {
                    Text("Enter to send · Shift+Enter for a new line")
                        .font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Button("Send") { model.ask("chat") }
                        .buttonStyle(.borderedProminent)
                        .disabled(!model.canSendChat)
                }
            }
            .padding(14)
        }
        .onAppear { if !model.searchVisible { model.chatFocus = UUID() } }
        .onChange(of: model.scope) { _, _ in
            if !model.searchVisible { model.chatFocus = UUID() }
        }
    }
}

private struct DiffIdentity: Hashable {
    let path: String
    let revision: String
}

private struct ReviewWindow: View {
    @ObservedObject var model: ReviewModel
    private var activityIsInline: Bool {
        guard model.inspector, let activity = model.activity else { return false }
        if activity.action == "chat" { return model.tab == 2 && model.scope == activity.path }
        return activity.action == "explain" && model.tab == 1 && model.selected == activity.path
    }
    var body: some View {
        VStack(spacing: 0) {
            ToolbarView(model: model)
            Divider()
            if let activity = model.activity, ["chat", "explain"].contains(activity.action), !activityIsInline {
                ActivityStatus(activity: activity, stop: model.stopAsk)
                .padding(.horizontal, 14)
                .padding(.vertical, 7)
                .background(sidebar)
                Divider()
            } else if let busy = model.busy, model.activity?.action != "chat" && model.activity?.action != "explain" {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text(busy == "load" ? "Loading change…" : "Waiting for the AOPS operator. Your draft and review progress are kept.")
                        .font(.caption)
                    Spacer()
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 7)
                .background(sidebar)
                Divider()
            }
            if !model.source.isEmpty && !model.sourceIsCurrent {
                Text("Open the new source or refresh to keep reviewing the loaded change.")
                    .font(.callout).foregroundStyle(.secondary)
            }
            if let error = model.error {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundStyle(Color(nsColor: .systemOrange))
                    Text(error)
                        .font(.callout)
                        .textSelection(.enabled)
                    Spacer()
                    Button { model.error = nil } label: { Image(systemName: "xmark") }
                        .buttonStyle(.plain)
                        .help("Dismiss error")
                }
                .padding(10)
                .background(Color(nsColor: .systemOrange).opacity(0.10))
                Divider()
            }
            HSplitView {
                FileSidebar(model: model)
                DiffPane(model: model)
                    // Selection and refresh can replace selectable text with the same row IDs.
                    .id(DiffIdentity(path: model.selected, revision: model.revision))
                if model.inspector { InspectorView(model: model) }
            }
        }
        .frame(minWidth: 850, minHeight: 520)
        .onAppear { model.start() }
        .sheet(isPresented: $model.simulationDialog) {
            SimulationWorkspace(model: model, simulation: model.simulation)
        }
    }
}

private final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
    }
}

private struct ReviewApplication: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var model = ReviewModel()
    var body: some Scene {
        WindowGroup("AOPS Review") {
            ReviewWindow(model: model)
        }
        .defaultSize(width: 1320, height: 820)
        .commands {
            CommandMenu("Review") {
                Button("Send chat") { model.ask("chat") }
                    .keyboardShortcut(.return, modifiers: [.command])
                    .disabled(!model.inspector || model.tab != 2 || !model.canSendChat)
                Button("Find in diff") {
                    model.openSearch()
                }
                .keyboardShortcut("f", modifiers: [.command])
                .disabled(model.current == nil)
                Button("Open source") { model.load() }
                    .keyboardShortcut("o", modifiers: [.command, .shift])
                Button("Refresh change") { model.refresh() }
                    .keyboardShortcut("r", modifiers: [.command, .shift])
                    .disabled(model.source.isEmpty || model.busy != nil)
                Button("Toggle read") { model.mark() }
                    .keyboardShortcut("d", modifiers: [.command, .shift])
                    .disabled(model.current == nil)
                Button("Next file") { model.move(1) }
                    .keyboardShortcut("]", modifiers: [.command, .shift])
                    .disabled(model.current == nil || model.orderedIndex + 1 >= model.files.count)
                Button("Previous file") { model.move(-1) }
                    .keyboardShortcut("[", modifiers: [.command, .shift])
                    .disabled(model.current == nil || model.orderedIndex == 0)
                Button("Review change") { model.prepareReview() }
                    .keyboardShortcut("r", modifiers: [.command, .option])
                    .disabled(!model.canAsk)
                Button("Toggle inspector") { model.inspector.toggle() }
                    .keyboardShortcut("i", modifiers: [.command, .option])
            }
        }
    }
}

private func simulationSelfTest() -> Bool {
    var plan = SimulationPlan()
    guard plan.validationError == nil, plan.hoursPerAgent == 30 else { return false }
    plan.personas.append(SimulationCase(name: " developer ", goal: "Review a change."))
    guard plan.validationError != nil else { return false }
    plan.personas[1].name = "Reviewer"
    plan.personas[1].goal = "Review\n a change."
    guard plan.validationError != nil else { return false }
    plan.personas[1].goal = "Review a change."
    plan.ratio = 1441
    guard plan.validationError != nil else { return false }
    plan.ratio = 1440
    guard plan.validationError == nil else { return false }
    let request = Request(action: "simulation_run", source: "/example", revision: "rev", plan: plan)
    guard let encoded = try? JSONEncoder().encode(request),
          let fields = (try? JSONSerialization.jsonObject(with: encoded)) as? [String: Any],
          Set(fields.keys) == Set(["action", "source", "revision", "plan"]),
          fields["source"] as? String == "/example" else { return false }
    let response = Data(#"{"simulation":{"revision":"rev","title":"Example","scope":"Current behavior","comparison":false,"saved":false,"plan":{"agents":4,"minutes":3,"ratio":600,"personas":[{"name":"User","goal":"Finish."}],"scenarios":[{"name":"Task","goal":"Open."}]},"report":{"agents":4,"completed":1,"elapsed_seconds":2.5,"expected":4,"gaps":["Three agents did not finish."],"journeys":[{"agent":1,"persona":"User","scenario":"Task","steps":["Open."],"before":"","after":"Opened.","issue":"Slow.","benefit":"Clear.","test":"","path":"","line":0,"severity":""}]}}}"#.utf8)
    guard let decoded = try? JSONDecoder().decode(Response.self, from: response).simulation,
          let report = decoded.report, let journey = report.journeys.first else { return false }
    return !decoded.comparison && report.completed == 1 && report.expected == 4 &&
        journey.issue == "Slow." && journey.benefit == "Clear." && journey.line == 0
}

@MainActor private func interactionSelfTest() -> Bool {
    let model = ReviewModel()
    model.source = "/fixture"
    model.sourceField = model.source
    model.fileScope = true
    model.draft = "Ask only about the selected file"
    guard !model.canSendChat else { return false }
    model.ask("chat")
    guard model.activity == nil, model.messages.isEmpty, !model.draft.isEmpty else { return false }

    func key(_ code: UInt16, _ flags: NSEvent.ModifierFlags = [], composing: Bool = false, repeating: Bool = false) -> ChatReturnAction {
        ChatReturnAction.resolve(keyCode: code, modifiers: flags, composing: composing, repeating: repeating)
    }
    guard key(36) == .send, key(76) == .send, key(36, .shift) == .newline,
          key(76, .command) == .send, key(36, composing: true) == .native,
          key(36, repeating: true) == .ignore, key(12) == .native else { return false }

    var reader = PhaseReader()
    guard reader.consume(Data("noise AOPS_PHASE:checking\nAOPS_PHA".utf8)).isEmpty,
          reader.consume(Data("SE:loading\nAOPS_PHASE:operator\nAOPS_PHASE:unknown\n".utf8)) == [.loading, .operatorWork],
          reader.consume(Data("AOPS_PHASE:fallback\nAOPS_PHASE:answer\n".utf8)) == [.fallback, .answer],
          reader.consume(Data((String(repeating: "x", count: 80) + "AOPS_PHASE:checking\nAOPS_PHASE:checking\n").utf8)) == [.checking]
    else { return false }

    let rows = parseDiff("@@ -1,2 +1,2 @@\n-Old a.b\n+NEW A.B a.b\n context\n")
    let matches = diffMatches("a.b", in: rows)
    guard matches.map(\.row) == [1, 2, 2], matches.map(\.range.location) == [4, 4, 8],
          diffMatches("a*b", in: rows).isEmpty else { return false }
    let reply = Data(#"{"answer":"ok","related_lines":[{"path":"t.py","line":5,"name":"test_a"},{"path":"t.py","line":"x","name":"bad"},{"path":"t.py","line":0,"name":"zero"},{"path":"u.py","line":2,"name":"test_b"},{"path":"u.py","line":3,"name":"test_c"},{"path":"u.py","line":4,"name":"test_d"}]}"#.utf8)
    guard let decodedReply = try? JSONDecoder().decode(Response.self, from: reply),
          relatedMatches(decodedReply.related_lines).map(\.name) == ["test_a", "test_b", "test_c"],
          relatedMatches(nil).isEmpty else { return false }
    let followUp = callerCheckDraft(path: "a/b.py", question: "Why?")
    guard followUp.contains("a/b.py"), followUp.contains("Why?"), followUp.contains("callers") else { return false }
    let head = String(repeating: "a", count: 40), base = String(repeating: "b", count: 40)
    let remote = githubRevisions(source: "https://github.com/org/repo/pull/1", revision: head + ":" + base)
    return remote?.head == "aaaaaaaa" && remote?.base == "bbbbbbbb" &&
        githubRevisions(source: "/local/repo", revision: head + ":" + base) == nil &&
        githubRevisions(source: "https://github.com/org/repo/pull/1", revision: head) == nil
}

@main private struct Entry {
    @MainActor static func main() {
        signal(SIGPIPE, SIG_IGN)
        if CommandLine.arguments.count == 2 && CommandLine.arguments[1] == "--self-test" {
            let rows = parseDiff("@@ -5,2 +7,3 @@\n same\n-old\n+new\n+extra\n\\ No newline at end of file\n")
            let report = try? JSONDecoder().decode(SecurityReport.self, from: Data(
                #"{"status":"blocked","checked":2,"total":2,"findings":[{"code":"SEC02","path":"two.py","line":1,"message":"Enable TLS verification."}]}"#.utf8))
            let ai = [
                Finding(path: "one.py", line: 1, severity: "Nit", body: "[Functional] Handle empty input.",
                        fix: nil, suggestion: nil),
                Finding(path: "one.py", line: 2, severity: "High", body: "[Security] Check access.",
                        fix: nil, suggestion: nil)
            ]
            let mixed = combinedFindings(report, ai)
            let security = mixed.filter { $0.kind == "Security" }
            let functional = mixed.filter { $0.kind == "Functional" }
            let partial = ["one.py": ReviewResult(verdict: "APPROVE", coverage: "One file.", findings: ai)]
            guard simulationSelfTest(), interactionSelfTest(), rows.count == 6, rows[1].old == 5, rows[1].new == 7,
                  rows[2].old == 6, rows[2].new == nil, rows[3].new == 8,
                  rows[4].new == 9, rows[5].kind == .note,
                  priority("Blocker") < priority("Should fix"),
                  priority("Should fix") < priority("Nit"),
                  report?.summary == "Local checks · Blocked · 2/2 files", report?.findings.first?.line == 1,
                  mixed.map({ severityLabel($0.finding.severity) }) == ["Blocker", "Blocker", "Nit"],
                  security.count == 2, security.first?.code == "SEC02", functional.count == 1,
                  VAPTReport(status: "expired", message: "VAPT report has expired.").summary ==
                    "Release blocked. VAPT report has expired.",
                  functional.first?.finding.body == "Handle empty input.",
                  summarizeReviews(partial, fileCount: 2) == "Partial review · 1/2 files · AI requested no changes",
                  ReviewResult(verdict: "APPROVE", coverage: "", findings: []).label == "AI requested no changes",
                  ReviewResult(verdict: "REQUEST_CHANGES", coverage: "", findings: []).label == "AI requested changes",
                  ReviewResult(verdict: "Incomplete · No verdict", coverage: "", findings: []).label == "Incomplete · No verdict" else {
                fputs("Review self-test failed\n", stderr)
                exit(1)
            }
            print("Review self-test passed")
            return
        }
        ReviewApplication.main()
    }
}
