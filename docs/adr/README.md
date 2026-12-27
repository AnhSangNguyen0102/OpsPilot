# Architecture Decision Records (ADRs)

Numbered Architecture Decision Records documenting significant design choices, trade-offs, and constraints in OpsPilot go here.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-k3s-on-vm-instead-of-aks.md) | Run the cloud demo on k3s in one Azure VM, not on AKS | accepted |
| [0002](0002-own-agent-loop-instead-of-a-framework.md) | Write the agent loop ourselves instead of using an agent framework | accepted |
| [0003](0003-parameterised-tools-instead-of-free-promql.md) | Give the agent parameterised tools, not free-form PromQL and LogQL | accepted |
| [0004](0004-state-snapshots-with-a-frozen-clock.md) | Record the state of an incident, not the tools' answers, and freeze the clock | accepted |
| [0005](0005-verify-evidence-in-code.md) | Verify a report's evidence in code, by field lookup with unit normalisation | accepted |
