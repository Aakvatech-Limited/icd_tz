# Container Reception equipment condition backlog

Base: version-16-hotfix. Cargo Container Inspection is out of scope.

| ID | Requirement | Status |
| --- | --- | --- |
| ICD-EIR-001 | Company-specific default and per-reception exception | Implemented in source; test pending |
| ICD-EIR-002 | Six surface SVG point annotation | Implemented in source; test pending |
| ICD-EIR-003 | Rectangle, ellipse, polygon and drag editing | Pending |
| ICD-EIR-004 | Detailed child records and evidence | Implemented in source; test pending |
| ICD-EIR-005 | Reuse Container State | Implemented in source |
| ICD-EIR-006 | Legacy classifications | Additive sync implemented; deletion reconciliation pending |
| ICD-EIR-007 | EIR annotated print | Pending |
| ICD-EIR-008 | Container-type templates and standard criteria | Pending |
| ICD-EIR-009 | Individual surface completion | Pending |
| ICD-EIR-010 | Navigation and permission-safe analytics | Pending |
| ICD-EIR-011 | Mobile and live site verification | Pending |

Acceptance: default off preserves existing operations; default on blocks submission without completion; untick with reason permits exceptions; saved policy stays unchanged if company setting changes; existing cargo inspection unaffected. No physical inspection is implied by an empty defect table. Verify EDI/legacy print and cancellation/amendment. Run bench migrate and scoped Frappe tests on Dev16 ICD before release.

Analytics: count submitted completed assessments, mandatory exceptions and receptions with recorded defects, grouped by posting date and company, respecting reception permissions. Verify actual existing Dock, Sidebar, Workspace, Number Cards, Chart and Dashboard exports before creating or linking new ones.

No official CEDEX mapping or repair tolerances asserted.
