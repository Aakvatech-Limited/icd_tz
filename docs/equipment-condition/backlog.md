# Container Reception and subsequent inspection

Target branch `version-16-hotfix` · [PR #776](https://github.com/Aakvatech-Limited/icd_tz/pull/776)

| ID | Acceptance criteria | Status and evidence |
| --- | --- | --- |
| ICD-EIR-001 | Default optional; when mandatory, incomplete submissions are blocked. A reception can opt out with a reason. A saved reception retains its company policy. | Implemented. Bench integration test covers the default, policy snapshot and waiver submission. Execution pending. |
| ICD-EIR-002 | Every face can be focused. Zooming, moving the camera and returning to a face preserve the saved point coordinates. | Implemented. Chromium verified all six face presets and point placement after zoom at desktop and touch viewport sizes. |
| ICD-EIR-003 | Create points, rectangles, ellipses and polygons. Translate a defect on its own face while keeping its entire geometry in bounds. | Implemented. Chromium verified point selection, rectangle drag, ellipse translation, rotation and pan. Python fixture tests validated all four stored shape types. |
| ICD-EIR-004 | Save defect classification, severity, dimensions, photograph and remarks on the reception. | Implemented. Saved-record and attachment permission checks pending on Dev16 ICD. |
| ICD-EIR-005 | Select damage classifications from Container State. | Implemented in DocType and form. |
| ICD-EIR-006 | Reconcile generated classifications while preserving manual and referenced rows. | Implemented. Existing-site reconciliation and legacy-format checks pending. |
| ICD-EIR-007 | EIR includes six face diagrams, numbered markers and rectangle, ellipse and polygon outlines. | Implemented. A fixture rendered all six views and all shape types through Jinja and Chromium PDF. Frappe print rendering pending. |
| ICD-EIR-008 | Select a schematic using container size/type. Display the company's approved inspection procedure for the reception. | Implemented for dry/high-cube, reefer, open-top and flat-rack schematics. System Manager can enter versioned criteria in ICD Setting. Authorized criteria must come from each company. |
| ICD-EIR-009 | Completion requires a status for every face and an explanation for inaccessible faces. | Implemented in server validation. Installed-site acceptance pending. |
| ICD-EIR-010 | Reception and yard inspection are discoverable from the ICD app. Show permission-filtered assessment counts and trends. | ICD entry and Sidebar reused. Workspace and Operations Dashboard link three standard Number Cards and a custom chart. Fixture aggregation and chart registration verified. Installed role/visibility checks pending. |
| ICD-EIR-011 | Verify clean install, upgrade, touch workflow, print, EDI and cancellation/amendment on Frappe v16. | Pending. Dev16 ICD currently lacks the equipment assessment fields. |
| ICD-EIR-012 | From an existing Cargo Container Inspection, open its accessible submitted gate-in reception, including for HBL cargo. | Implemented through the existing Container relationship. Installed-site FCL/HBL and role tests pending. |

## Metric definitions

Each metric counts a submitted Container Reception once. The Completed card uses the completion flag. The Waived card requires a Mandatory policy snapshot and an unticked requirement. Receptions with Recorded Defects counts receptions with a positive defect count regardless of the number of defects. A reception can contribute to more than one metric. Cards count across readable history. The chart bins the same metrics by posting month and optionally filters to a company, with up to 12 months per query. The custom chart queries readable reception rows per request.

## Release verification

- Use disposable sites for the exact PR head fresh install and for an upgrade from the PR base. Run `bench --site <test-site> migrate` and `bench build --app icd_tz`.
- Run the scoped `test_equipment_annotation`, `test_container_reception`, `test_container_inspection` and `test_workspace` modules.
- On Dev16 ICD verify policy default and waiver, saved criteria, six surface statuses, amendments and cancellation, legacy classifications/EDI, EIR PDF, mobile annotation and cargo-inspection navigation.
- Confirm the workspace and operations dashboard render for permitted roles, with reception totals restricted to companies and records they can read.
