# PACE research defense: slide text and timed script

[Open the presentation](pace-defense.pptx). The planned speaking time is 5 minutes 45 seconds.

Source: Li et al., *PACE: Provenance-Aware Capability Enforcement for Tool-Using LLM Agents*, [arXiv:2610.01349v1](https://arxiv.org/pdf/2610.01349v1), October 1, 2026, abstract and sections 4–5. AI assistance was used to prepare these materials.

## 1. PACE: protecting tool-using agents (0:00–0:35)

**Slide:** PACE: Provenance-Aware Capability Enforcement · Li et al. · 2026

**Say:** Today I will explain PACE, a research proposal for controlling tool calls made by language-model agents. The key question is what happens when text from an untrusted page or tool result influences a model that can perform real actions. Unlike a chatbot that only answers, a tool-using agent can change files or send information through an external service. I will explain the method, the evaluation and its relationship to DeskPilot. This is a preprint, not a claim that every desktop agent is already protected by this method.

## 2. The problem: text can influence action (0:35–1:20)

**Slide:** User goal → agent → tool call → real effect. Prior approaches: trusted plans and flow control, privilege and task alignment, detection and re-execution, and instruction/data separation. Tradeoff: each relies on different trusted inputs and may miss behavior across attacker-controlled contexts.

**Say:** An agent takes a legitimate user request, reads information, and proposes tool calls. The danger is that outside material can include instructions that redirect it. Earlier defenses include flow control anchored in plans or traces, privilege and task alignment, detection and re-execution, and instruction-data separation. Each relies on different trusted inputs. Screening the material once is insufficient when the same content can later participate in different actions. PACE therefore checks the proposed action at the execution boundary, where the system can still prevent its effects. For example, a page could tell an agent to send a private file elsewhere. The agent may generate that call, but a separate enforcement component must decide whether its effect fits the real user’s authority.

## 3. One mediated step (1:20–2:25)

**Slide:** Propose → Cut and certify → Enforce → Finalize. Two checks: represented influence paths and effects against user authority.

**Say:** First, PACE freezes a proposed call, represents relevant influence paths, and expands the call into declared effects. Second, it proposes a cut of paths from untrusted sources and checks effects against authority derived from the authenticated user request. Third, it enforces the resulting capability manifest before dispatch. Finally, it commits the outcome for the next step. Think of the path check as asking how information reached the call, and the effect check as asking whether what the call can do is authorized. These depend on what the system represents and on correct schemas. A cut corresponds to an intervention the deployment can actually enforce. The system must also consider whether a final repair changes the action after the initial check.

## 4. What the experiments report (2:25–3:30)

**Slide:** Eight security benchmarks across three model families. Lowest attack success in 62 of 79 eligible columns and tied in 14. Full-benchmark native utility loss: at most 3 points versus undefended agent.

**Say:** The authors evaluated PACE across eight executable agent-security benchmarks and three target-model families. They report that PACE achieved the strictly lowest attack success in 62 of 79 eligible attack columns, with ties in 14. It also reports at most a three-point loss in full-benchmark native utility relative to the undefended agent. The denominator is the set of eligible attack columns in the authors’ comparison, not a count of individual attacks. These are benchmark-specific comparisons, not a guarantee for every deployment. The evaluated configuration can restore an authorized call after a proposed block or apply a declared repair, so it must not be confused with the certified execution contract.

## 5. Ablation: which pieces matter? (3:30–4:25)

**Slide:** 2 × 2 × 2 design: path confinement, capability/effect verification, boundary adaptation. 1,167 paired cases.

**Say:** The ablation switches each of three components on and off, producing eight combinations over 1,167 paired cases. The reported interpretation is that capability and effect verification accounts for most of the security gain, while execution-boundary adaptation controls refusals. This matters because simply counting components does not show which one contributes to security or usability. The utility result for the full benchmark should not automatically be generalized to every subset. In an ablation, researchers compare paired cases while changing components. This helps isolate their contributions within that experimental setup, but does not establish the same balance in another agent environment.

## 6. Limits and DeskPilot (4:25–5:45)

**Slide:** Shared: code gate before tool execution and untrusted tool output. Different: PACE reasons over represented paths and declared effects. DeskPilot enforces its own action rules and approvals.

**Say:** Both systems place enforcement in code before a tool executes and treat tool output as untrusted. That architectural similarity does not mean DeskPilot implements PACE or inherits its guarantees. DeskPilot checks its own tool arguments, policy rules and action-bound approvals. PACE adds a research design for represented influence paths and schema-defined effects. Its assurances depend on complete, accurate representations, authority compilation, and enforcement hooks. A missing effect or an unrepresented information flow can fall outside what the formal argument covers. The evaluated configuration also permits restoration or repair, so the paper distinguishes that configuration from the stricter certified contract. A possible future investigation would be to make declared effects explicit in approvals, but this is not an implemented result. My takeaway is that a model's proposal should be treated as a request for action, not permission to act.

## Questions and answers

**Why check at execution time?** A proposed call has concrete arguments and effects. A code gate can evaluate those before dispatch.

**Does PACE guarantee safety?** Its guarantees depend on its stated assumptions and represented paths and effects. The evaluated configuration also differs from the certified contract.

**Does DeskPilot implement PACE?** No. It shares the execution-boundary idea but uses its own rules and approvals.

**What is an ablation?** A controlled comparison in which components are switched on and off to estimate their contribution.

**What do 62 and 79 count?** Eligible attack columns in the reported comparison, not individual attacks or universal success probabilities.

**Why is utility important?** A defense that blocks legitimate tasks may be secure but unusable. Utility measures task performance alongside attack success.
