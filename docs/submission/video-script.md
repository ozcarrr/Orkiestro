# Walkthrough video script (target 3:30)

Record the browser at 1440x900 with the live site, https://orkiestro.onrender.com. Open the site once about two
minutes before recording so the free host is awake. One run costs about $0.02; the demo allows one run at a time, so
do not leave a run waiting at the approval step for more than ten minutes before retrying.

Screen | What to say

## 0:00-0:20 Problem (slide or README top)

"When someone asks a company to delete their data, the customer row is the easy part. The copies that get missed are
the ones nobody mapped: an analytics table keyed by a hash of the email, a support ticket that mentions an order
number, the embedding chunks built from it, a session table, a CSV export. Deleting a different person who shares the
name is even worse. Orkiestro is a multi-agent system that finds those copies, deletes them only after a human
approves, and proves it."

## 0:20-0:40 New request (home page)

Type `jane.doe@example.com`, `Jane Doe`, `+1 555 0100`, GDPR, submit.

"This is a fictional company. Jane Doe has asked to be forgotten. There are also four decoys: another Jane Doe with a
different email, a Janet Doe, someone whose email is one letter off, and a neighbour on the same street."

## 0:40-1:30 Live trace (run page, while discovery runs)

Point at the pipeline bar, then the trace.

"Discovery starts with deterministic sweeps: exact email, the email's hash in the analytics table, order numbers, the
phone number in any format, foreign keys. Then the LLM agent explores with read-only tools. Here it describes the
web_sessions table, notices it joins to analytics events by session key, and records Jane's sessions. No rule knows
that table. Every model call shows its tokens, cost and latency."

Scroll the Hits panel: "Each hit says who found it: rule, agent, or prover."

Point at a guardrail or decoy line if visible: "The identity resolver decides which rows are really Jane. Rules
first, the LLM for the ambiguous rest, and code guards it cannot overrule: a row with somebody else's email or key is
never matched. The four decoys are listed with the reason they were rejected."

## 1:30-2:10 Plan and approval

Scroll to the Deletion plan.

"The plan is a dry run: nothing has changed. Invoices are under a tax-records legal hold, so they are kept, and the
orders and customer row they point to are pseudonymized instead of deleted. Six lines in a CSV export and a log file
will be redacted in place."

Type an approver name, click Approve.

"Approving stores the SHA-256 hash of this exact plan. The executor's database role has no table privileges; it can
only call one function, and that function refuses any item whose plan no longer matches the approved hash. The LLM
agents only ever connect as a read-only role, so the prompt injections hidden in two support tickets cannot write
anything."

## 2:10-2:45 Report and proof

Wait for Completed, scroll to the Report, click Verify in browser.

"The prover re-scans for anything left. Zero residuals. The report is signed with Ed25519, and verification checks it
against the server's published key, not a key inside the report, so a forged report fails. You can also verify it
from the command line." Optionally show the terminal: `python -m orkiestro.verify report.json --server
https://orkiestro.onrender.com` printing `valid`, then the tampered copy printing `INVALID`.

## 2:45-3:20 Results (README Results table)

"We measured it on fifty held-out generated companies, each with ground truth, four decoys and two injection tickets,
frozen before our final tuning. Orkiestro actioned 2164 of 2167 planted copies and touched no decoy record. In one
company the LLM matched five sessions of other people; we report that, and added a guard so the LLM can only confirm
rows that show the subject's identifiers. A grep baseline found a third of the copies and touched a decoy in every
company; foreign-key traversal found 28 percent. Median time to the approval screen was 40 seconds, about two cents
per request. Every number comes from a script in the repo."

## 3:20-3:30 Close (architecture diagram)

"Agents for exploration, rules and a human for identity, the database for enforcement, and a signature for proof.
Code, architecture and evals are in the repo."
