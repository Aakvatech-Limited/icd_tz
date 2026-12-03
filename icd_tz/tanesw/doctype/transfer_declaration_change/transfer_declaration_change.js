const EDITABLE_STATUSES = ["", "A01", "A05", "D09"];
const METHOD = "icd_tz.tanesw.api.declaration_change.";

frappe.ui.form.on("Transfer Declaration Change", {
  refresh(frm) {
    if (frm.is_new()) return;

    if (frm.doc.change_no) {
      frm.add_custom_button(
        __("Refresh from TANeSW"),
        () => call(frm, "refresh_from_tanesw"),
        __("TANeSW")
      );
    }
    if (!EDITABLE_STATUSES.includes(frm.doc.status || "")) return;

    frm.add_custom_button(
      __("Save to TANeSW"),
      () => frm.save().then(() => call(frm, "save_to_tanesw")),
      __("TANeSW")
    );
    if (frm.doc.change_no) {
      frm.add_custom_button(
        __("Submit to TANeSW"),
        () =>
          frappe.confirm(
            __("Submit this {0} to TANeSW?", [__(frm.doc.change_type)]),
            () => frm.save().then(() => call(frm, "submit_to_tanesw"))
          ),
        __("TANeSW")
      );
    }
    frm.add_custom_button(
      __("Delete"),
      () =>
        frappe.confirm(
          __("Delete this {0} here and on TANeSW?", [__(frm.doc.change_type)]),
          () =>
            frappe
              .call({
                method: METHOD + "delete_on_tanesw",
                args: { name: frm.doc.name },
                freeze: true,
              })
              .then(() =>
                frappe.set_route(
                  "Form",
                  "Transfer Declaration",
                  frm.doc.transfer_declaration
                )
              )
        ),
      __("TANeSW")
    );
  },
});

function call(frm, method) {
  return frappe
    .call({
      method: METHOD + method,
      args: { name: frm.doc.name },
      freeze: true,
    })
    .then(() => frm.reload_doc());
}
