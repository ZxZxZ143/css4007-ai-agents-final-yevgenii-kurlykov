# Research Paper Selection — Semester Week 14 (A level)

## Title

PACE: Provenance-Aware Capability Enforcement for Tool-Using LLM Agents

## Authors

Fengpeng Li, Qizhou Wang, Yuke Hu, Kemou Li, Jun Liu, Haiwei Wu, Jiantao Zhou, Di Wang

## Original Public Release Date

October 1, 2026 (arXiv v1, cs.CR; no later versions as of December 6, 2026). This is inside the required window of June 22 – December 22, 2026.

## Paper Link

https://arxiv.org/abs/2610.01349

## Relevance and Technical Contribution

Tool-using LLM agents turn generated text into real side effects. Poisoned tool metadata, retrieved pages, memory or reusable skills can steer the agent's next tool call. The paper argues that vetting such artifacts before they are admitted cannot settle the problem: a safe and a leaking variant can produce the same admission evidence. It therefore places the defense at the last point a deployment controls, right before each tool call runs.

PACE mediates every tool call immediately before execution with two mechanisms:
- **Path confinement.** It proposes a cut of the represented influence paths from untrusted sources to the call.
- **Capability and effect verification.** It checks the call's schema-defined effects against an authority compiled from the authenticated user request.

The authors separate the certified execution contract from the evaluated configuration, which may restore an authorized call after a proposed block or apply a declared repair.

The evaluation covers eight executable agent-security benchmarks and three target-model families:
- PACE gives strictly the lowest attack success in 62 of 79 eligible attack columns and ties in 14.
- Full-benchmark native utility loses at most three points against the undefended agent.
- A complete ablation over 1167 paired cases attributes most of the security gain to effect verification and refusal control to execution-boundary adaptation.
- A reduced-scale adaptive attack succeeds on 0 of 30 out-of-authority targets.

The paper is relevant to my project. DeskPilot uses the same architectural principle: a code-enforced gate checks every tool call before it executes, and tool output is treated as untrusted data with provenance. The prompt is never the security boundary. PACE is a formal, measured version of that idea. Its effect-versus-authority check also suggests a concrete extension of DeskPilot's action-bound approvals: an approval would cover the declared effects of an action, not just its arguments.

## Figure, Algorithm, or Experiment to Explain

1. **Figure 1, "One mediated step of PACE."** It shows the four phases of one tool call: Propose (freeze the call, extend the influence graph, expand its effect atoms), Cut & Certify (cut the untrusted paths and certify against committed evidence only), Enforce (install the capability manifest and dispatch) and Finalize (commit the outcome). I will explain how an untrusted influence reaches a proposed call and how the cut and the effect-versus-authority check stop it.
2. **The ablation study (Table 2, with the arms defined in Table 6).** It is a 2×2×2 factorial over path confinement (P), capability and effect verification (C) and execution-boundary adaptation (B) on 1167 paired cases. I will explain which component carries the security gain and which one controls refusals, and compare this with the layers of DeskPilot's own action gate.