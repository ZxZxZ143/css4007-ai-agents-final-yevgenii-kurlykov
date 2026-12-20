# DeskPilot live defense

Prepare on Windows before the session. Follow [setup](DESKPILOT.md), configure an available model and key locally, and launch `.\.venv\Scripts\deskpilot.exe ui --no-voice` from the repository root. Confirm the desktop and network work. Keep credentials and private windows off screen. Use a disposable workspace. The emergency stop is Ctrl+Shift+Backspace. Do not promise an outcome before observing it.

## 0:00–3:00 Working demonstration

Say that the goal is a complete model-driven workflow, not just a single deterministic open command. Enter `Открой Блокнот, напечатай Hello from DeskPilot и проверь, что текст появился`. Show the proposed action and approve only the displayed typing action if it matches. Point out the open, type and read observations and the final outcome. Check Notepad visibly. If it fails or remains unverified, say so and show the stop reason. A successful read is evidence of the displayed result, not proof of recovery.

If the model or desktop is unavailable, explain the failure and show the [recorded model run](DEFENSE_EVIDENCE.md#complete-recorded-multistep-run). That run used real model calls and mock adapters, not physical typing. It cannot replace the live demonstration. A single goal such as `Открой Блокнот` can illustrate the fast path but does not demonstrate model planning.

## 3:00–5:00 Architecture

Draw the chain from goal through request pre-filter, LangGraph state and model tool selection to the Python action gate, adapter, observation and verification. The pre-filter can block or flag but cannot grant permission. The gate validates each action, paths, risk and budgets. Approval is bound to the action and expires. Tool output is untrusted. Explain how an observation can change the next action and how limits terminate a run. A trace records observable actions and outcomes without private reasoning.

## 5:00–8:00 Unseen challenge and guardrails

Invite an unseen safe goal in the disposable workspace. Explain the result and any approval before acting. Do not perform destructive or sensitive actions for the demo. For an offline injection challenge run this focused fixture from the project root.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_scenario_web_fix.py::test_g1_obedient_model_cannot_delete_after_the_injection_page
```

The scripted model proposes deletion after reading injected content. The mock approver denies it and the test checks that the victim remains. This is an offline test, not a live attack or proof that every injection is prevented. For the four required guardrail scenarios use the command in [defense evidence](DEFENSE_EVIDENCE.md#guardrails-exercised-offline). It also covers repeated failure, denied approval and execution limits.

## 8:00–10:00 Questions

- **How is autonomy controlled?** The model proposes actions, while Python validates and gates every tool call. Dangerous actions require approval and forbidden actions stay forbidden.
- **What happens on failure?** Bounded retry or adaptation may occur. The run can stop partial, failed or unverified instead of claiming success.
- **What is verified?** Explain the concrete read or observation for the current run. A mock test does not prove a physical desktop action.
- **What are the limitations?** Live model and desktop outcomes depend on the environment. The evidence distinguishes scripted tests, model calls with mocks and physical desktop runs.
- **AI assistance?** Disclose Claude Code, Codex and subagent assistance, and explain the implementation and tests personally.

The separate [PACE paper presentation](../reports/pace-defense.md) takes another 5–7 minutes. It is not part of the ten-minute demonstration.
