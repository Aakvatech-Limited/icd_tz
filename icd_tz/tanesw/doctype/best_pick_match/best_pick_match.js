frappe.ui.form.on("Best Pick Match", {
  refresh(frm) {
    const candidates = (frm.doc.candidate_orders || "")
      .split("\n")
      .filter(Boolean);
    if (frm.doc.status === "Matched" || !candidates.length) return;

    frm.add_custom_button(__("Set on Order"), () =>
      frappe.prompt(
        {
          fieldname: "movement_order",
          fieldtype: "Select",
          label: __("Movement Order"),
          options: candidates,
          reqd: 1,
        },
        ({ movement_order }) =>
          frappe
            .call({
              method: "icd_tz.tanesw.best_pick.set_on_order",
              args: { name: frm.doc.name, movement_order },
              freeze: true,
            })
            .then(() => frm.reload_doc()),
        __("Set Container {0} on Order", [frm.doc.container_no])
      )
    );
  },
});
