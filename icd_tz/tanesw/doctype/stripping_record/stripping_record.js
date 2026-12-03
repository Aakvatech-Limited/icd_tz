frappe.ui.form.on("Stripping Record", {
  refresh(frm) {
    if (frm.doc.status !== "Failed") return;
    frm.add_custom_button(__("Report Again"), () =>
      frappe
        .call({
          method: "icd_tz.tanesw.api.stripping_record.report_again",
          args: { name: frm.doc.name },
          freeze: true,
        })
        .then(() => frm.reload_doc())
    );
  },
});
