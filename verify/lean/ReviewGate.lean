prelude
import Init.Core
import Init.Tactics

/- Concrete observations of bin/aops review_disposition, bound by test_gate_exhaustive.
   The four bits are observations at the decision point. This theorem assumes the
   clock, checkout comparison, coverage and check results are accurate. It does
   not prove the observers, external processes, diffs or reviewer correct. -/
inductive Candidate where
  | yes | no | missing
  deriving DecidableEq

inductive Outcome where
  | APPROVE | REQUEST_CHANGES | inputs_changed | review_timeout
  | incomplete | checks_failed | no_verdict
  deriving DecidableEq

def disposition : Candidate → Bool → Bool → Bool → Bool → Outcome
  | .yes, false, false, false, false => .inputs_changed
  | .yes, false, false, false, true => .inputs_changed
  | .yes, false, false, true, false => .inputs_changed
  | .yes, false, false, true, true => .inputs_changed
  | .yes, false, true, false, false => .inputs_changed
  | .yes, false, true, false, true => .inputs_changed
  | .yes, false, true, true, false => .inputs_changed
  | .yes, false, true, true, true => .inputs_changed
  | .yes, true, false, false, false => .review_timeout
  | .yes, true, false, false, true => .review_timeout
  | .yes, true, false, true, false => .review_timeout
  | .yes, true, false, true, true => .review_timeout
  | .yes, true, true, false, false => .incomplete
  | .yes, true, true, false, true => .incomplete
  | .yes, true, true, true, false => .checks_failed
  | .yes, true, true, true, true => .APPROVE
  | .no, false, false, false, false => .inputs_changed
  | .no, false, false, false, true => .inputs_changed
  | .no, false, false, true, false => .inputs_changed
  | .no, false, false, true, true => .inputs_changed
  | .no, false, true, false, false => .inputs_changed
  | .no, false, true, false, true => .inputs_changed
  | .no, false, true, true, false => .inputs_changed
  | .no, false, true, true, true => .inputs_changed
  | .no, true, false, false, false => .review_timeout
  | .no, true, false, false, true => .review_timeout
  | .no, true, false, true, false => .review_timeout
  | .no, true, false, true, true => .review_timeout
  | .no, true, true, false, false => .incomplete
  | .no, true, true, false, true => .incomplete
  | .no, true, true, true, false => .checks_failed
  | .no, true, true, true, true => .REQUEST_CHANGES
  | .missing, false, false, false, false => .inputs_changed
  | .missing, false, false, false, true => .inputs_changed
  | .missing, false, false, true, false => .inputs_changed
  | .missing, false, false, true, true => .inputs_changed
  | .missing, false, true, false, false => .inputs_changed
  | .missing, false, true, false, true => .inputs_changed
  | .missing, false, true, true, false => .inputs_changed
  | .missing, false, true, true, true => .inputs_changed
  | .missing, true, false, false, false => .review_timeout
  | .missing, true, false, false, true => .review_timeout
  | .missing, true, false, true, false => .review_timeout
  | .missing, true, false, true, true => .review_timeout
  | .missing, true, true, false, false => .incomplete
  | .missing, true, true, false, true => .incomplete
  | .missing, true, true, true, false => .checks_failed
  | .missing, true, true, true, true => .no_verdict

theorem approval_iff (v : Candidate) (current timely complete checked : Bool) :
    disposition v current timely complete checked = .APPROVE ↔
      v = .yes ∧ current = true ∧ timely = true ∧ complete = true ∧ checked = true := by
  cases v <;> cases current <;> cases timely <;> cases complete <;> cases checked <;> decide

theorem preserve_request (v : Candidate) (current timely complete checked : Bool) :
    disposition v current timely complete checked = .REQUEST_CHANGES ↔
      v = .no ∧ current = true ∧ timely = true ∧ complete = true ∧ checked = true := by
  cases v <;> cases current <;> cases timely <;> cases complete <;> cases checked <;> decide

#print axioms approval_iff
#print axioms preserve_request
