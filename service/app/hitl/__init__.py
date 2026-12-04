"""Human-in-the-loop waits (docs/plan.md §3's `interrupt 表` seam; ADR-012).

One package, one mechanism: permission approvals, `ask_user` questions, plan
approvals and MCP elicitations (T11.4) are all the same wait — a durable
``interrupt`` row, an in-process future, a bounded timeout, and an answer that
may arrive after a restart. The modules here own the *wait*; what the answer
means belongs to whoever raised it (T8.2's gate, T8.3's tool, T8.4's plan).
"""
