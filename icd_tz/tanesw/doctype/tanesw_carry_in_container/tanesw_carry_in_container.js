frappe.ui.form.on("TANeSW Carry In Container", {
  refresh(frm) {
    if (frm.doc.status !== "Failed") return;
    frm.add_custom_button(__("Report Again"), () =>
      frappe
        .call({
          method: "icd_tz.tanesw.api.carry_in.report_again",
          args: { name: frm.doc.name },
          freeze: true,
        })
        .then(() => frm.reload_doc())
    );
  },
});
