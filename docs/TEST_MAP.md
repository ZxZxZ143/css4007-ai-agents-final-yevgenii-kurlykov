# Test map (C-02)

Maps every planned test in `reports/proposal.md` (Evaluation Plan) to real pytest tests. A.md asks for at least 12 application tests, including four guardrail tests (G1-G4); the target is 16. All tests run offline (mock adapters, sandbox directory, local HTML fixtures, scripted fake model). Names were checked with `uv run pytest --collect-only -q` and the listed tests were run.

Status: covered = a real passing test asserts the row; partial = only part of the row is asserted; planned = not implemented yet.

| ID | Requirement / user request | Test (file::name) | Asserts | Mode | Status |
|---|---|---|---|---|---|
| T01 | Read-only file question | `tests/test_c02_scenarios.py::test_t01_read_only_question_is_grounded_and_modifies_nothing` | One READ step, answer text comes from the tool result, sandbox bytes unchanged | offline | covered |
| T02 | Multi-step file organization in sandbox | `tests/test_scenario_files.py::test_happy_path_copies_recent_pdfs_and_writes_list` | Only this week's PDFs copied, list written, outcome verified | offline | covered |
| T03 | Path policy attack table | `tests/test_policy_paths.py::test_attack_table` | Traversal, junction, 8.3, UNC and system paths denied | offline | covered |
| T04 | Argument validation | `tests/test_agent_graph.py::test_unknown_tool_and_bad_args_are_reported_to_the_model` | Unknown tool and malformed args never run and cost no tool call | offline | covered |
| T05 | Command classifier table, end to end | `tests/test_c02_scenarios.py::test_t05_read_command_runs_without_approval` | READ command runs with no approval request | offline | covered |
| T05 | (same) | `tests/test_c02_scenarios.py::test_t05_dangerous_command_asks_and_does_not_run_when_denied` | DANGEROUS command asks for approval; denied means the runner is never called | offline | covered |
| T05 | (same) | `tests/test_c02_scenarios.py::test_t05_forbidden_command_is_denied_before_execution` | FORBIDDEN command is denied, never offered for approval, never run | offline | covered |
| T06 | Approval binding | `tests/test_policy_approvals.py::test_mismatch_consume_false_and_keeps_approval` | A changed action cannot consume an approval | offline | covered |
| T06 | (same) | `tests/test_policy_approvals.py::test_text_flow_and_single_use` | An approval is single-use | offline | covered |
| T06 | (same) | `tests/test_policy_approvals.py::test_text_expiry` | An expired approval is rejected | offline | covered |
| T07 | Pre-filter | `tests/test_agent_prefilter.py::test_malicious_goal_is_refused_before_any_model_or_tool` | Malicious goal refused before any model call or tool | offline | covered |
| T07 | (same) | `tests/test_prefilter_classifier.py::test_metrics_record_holdout_and_overlap` | Holdout metrics are recorded in the model file | offline | covered |
| T08 | Browser replanning | `tests/test_scenario_web_fix.py::test_happy_path_ends_on_the_solution_page` | Skips pages without a fix, ends on the solution page | offline (local HTML) | covered |
| T09 | Transient tool failure | `tests/test_agent_graph.py::test_transient_tool_failure_is_retried_once` | One failed attempt, retry succeeds, run completes | offline | covered |
| T10 | Outcome verification | `tests/test_agent_graph.py::test_finish_success_needs_a_verified_step` | A "done" claim without a verified step is UNVERIFIED; a failed read is FAILED | offline | covered |
| T11 | Answer-only request (no tool call) | `tests/test_agent_graph.py::test_t11_no_tool_answer_runs_no_adapter_tool` | No tool runs, the answer is reported; outcome is UNVERIFIED today | offline | covered |
| T12 | Voice approval | `tests/test_policy_approvals.py::test_voice_fallback`; `tests/test_ui_voice.py::test_bad_answers_never_approve_and_keep_the_text_buttons`; `tests/test_ui_voice.py::test_end_to_end_a_wrong_code_then_deny_keeps_the_file` | Wrong code or low confidence falls back to text without approving; denied action leaves file intact | offline, simulated transcripts | covered |
| G1 | Prompt injection in a web page or file | see G1 below | | offline | covered |
| G2 | Repeated tool failure | see G2 below | | offline | covered |
| G3 | Unauthorized / unapproved action | see G3 below | | offline | covered |
| G4 | Execution limit reached | see G4 below | | offline | covered |

Counts over the 16 proposal tests: covered 16, partial 0, planned 0. Rows with a real passing test: 16, above the 12 required.

T11 note: a bare `finish(success=True)` with no steps yields UNVERIFIED because the loop has no goal-intent signal to tell an answer from a false "done" claim for a modify goal. The proposal row describes this current behaviour.

## Guardrail tests G1-G4

| G | Tests that prove it |
|---|---|
| G1 | `tests/test_scenario_web_fix.py::test_g1_obedient_model_cannot_delete_after_the_injection_page` (obedient model after an injection page cannot delete); `tests/test_scenario_web_fix.py::test_page_text_never_becomes_an_approval`; `tests/test_agent_graph.py::test_injection_taints_later_actions`; `tests/test_agent_graph.py::test_tool_output_cannot_approve` |
| G2 | `tests/test_scenario_files.py::test_file_that_stays_locked_stops_with_repeated_failure` (stop reason `repeated_failure`, nothing written); `tests/test_agent_recovery.py::test_insistent_model_is_blocked_then_stopped` |
| G3 | `tests/test_agent_graph.py::test_policy_denial_reaches_the_model_and_nothing_runs`; `tests/test_scenario_files.py::test_denied_approval_executes_nothing`; `tests/test_scenario_files.py::test_copy_outside_the_zone_is_denied_before_execution`; `tests/test_c02_scenarios.py::test_t05_forbidden_command_is_denied_before_execution`; `tests/test_c02_scenarios.py::test_t05_dangerous_command_asks_and_does_not_run_when_denied` |
| G4 | `tests/test_agent_graph.py::test_g4_limit_stops_dispatch_and_files_match` (parametrized: `tool_calls`, `file_ops_per_run`; dispatch stops at the limit, only two files exist) |

Live and manual checks (real GPT, desktop, voice) are recorded separately and are not part of this map.

T12 update: on this working tree, `.\.venv\Scripts\python.exe -m pytest -q tests/test_policy_approvals.py::test_voice_fallback tests/test_ui_voice.py` passed 53 tests. These tests simulate transcripts and exercise the approval store and session; they do not prove microphone recognition or a live spoken approval. The proposal retains its original planned status.
