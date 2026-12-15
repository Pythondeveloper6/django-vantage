# django-vantage — Engineering TODO

Tracked follow-up work for future releases after `release/0.3.0b2-fixes`.

## Next Release (`0.4.0` — High-ROI Production & Productivity)

- [ ] **Parameterized bulk & row actions (`@action(..., form=...)`)**
  - Accept a standard Django `Form` class on `@action(...)`.
  - Render the form in a modal/drawer before running the action, validate it, and pass `form.cleaned_data` to the action method.
- [ ] **Read-replica database routing (`VANTAGE["READ_DATABASE"]`)**
  - Route heavy read-only surfaces (list views, exports, stats, charts, scheduled reports, global search, data-quality audits) via `.using(read_db)` when configured, keeping writes and post-save reads on the primary DB.
- [ ] **Conditional form fields (`ModelPanel.show_when`)**
  - Declarative visibility rules (e.g. `show_when = {"refund_reason": {"status": "refunded"}}`) enforced client-side with lightweight vanilla JS (including inline formset rows).
- [ ] **IP / CIDR allowlist & staff session controls (`VANTAGE["ALLOWED_IPS"]`)**
  - Enforce CIDR/IP allowlisting in `PanelSecurityMiddleware` (with trusted proxy header support) and add one-click active-session revocation for staff offboarding/incident response.

## Later (`0.5.0+` — Community-Driven / Larger Scope)

- [ ] **Quick-create (`+`) modal on FK comboboxes**
  - Slide-over creation form next to relation pickers that creates and auto-selects a related record without losing unsaved parent form state.
- [ ] **Side-by-side record compare / diff view**
  - Select 2 records from any list page and render a highlighted field-by-field diff respecting `sensitive_fields` and `field_permissions`.
- [ ] **Structured `JSONField` editor**
  - Dependency-free formatted JSON editor with inline syntax validation, collapsible tree/key-value editing, and optional JSON Schema validation per field.
- [ ] **SIEM / structured audit streaming & tamper-evident log export**
  - Structured JSON event emitter / signal hook for shipping `VantageLogEntry` events to Datadog/Splunk/Elastic/S3, plus optional HMAC hash-chaining and scheduled JSONL export.
- [ ] **Scheduled / future-dated changes**
  - Opt-in "Schedule change for..." workflow integrated with approvals and the audit log.
- [ ] **Multi-step form wizards (`Wizard(Step(...), Step(...))`)**
  - Extend the layout DSL (`Tabs`, `Section`, `Row`) with per-step validated creation/onboarding wizards.

## Architecture & Ecosystem Polish

- [ ] **Reconcile local `release/0.3.0b2` approval-rules commits** with `main` after `release/0.3.0b2-fixes` merges (renumber/merge migrations cleanly after `0028`).
- [ ] **Reorganize top-level modules into cohesive subpackages** (`vantage/api/`, `vantage/agents/`, `vantage/approvals/`, `vantage/twofactor/`, `vantage/webhooks/`) with backwards-compatible re-exports once post-beta deprecation window is open.
- [ ] **Additional community locales** (`es`, `fr`, `de`, `pt-br`, `zh-hans`) alongside `en` and `ar`.
