const EDITABLE_STATUSES = ["", "A01", "A05", "D09"];
const METHOD = "icd_tz.tanesw.api.transfer_declaration.";
const APPROVED = "D06";

frappe.ui.form.on("Transfer Declaration", {
  refresh(frm) {
    if (frm.doc.status === APPROVED) {
      for (const change_type of ["Amendment", "Cancellation"]) {
        frm.add_custom_button(
          __(change_type),
          () => start_change(frm, change_type),
          __("TANeSW")
        );
      }
    }
    if (frm.is_new() || !EDITABLE_STATUSES.includes(frm.doc.status || ""))
      return;

    frm.add_custom_button(
      __("Add Containers"),
      () => pick_containers(frm),
      __("TANeSW")
    );
    frm.add_custom_button(
      __("Save to TANeSW"),
      () => send(frm, "save_to_tanesw"),
      __("TANeSW")
    );
    frm.add_custom_button(
      __("Submit to TANeSW"),
      () => send(frm, "submit_to_tanesw"),
      __("TANeSW")
    );
    frm.add_custom_button(
      __("Delete"),
      () =>
        frappe.confirm(__("Delete this declaration here and on TANeSW?"), () =>
          frappe
            .call({
              method: METHOD + "delete_on_tanesw",
              args: { name: frm.doc.name },
              freeze: true,
            })
            .then(() => frappe.set_route("List", "Transfer Declaration"))
        ),
      __("TANeSW")
    );
  },
});

function send(frm, method) {
  frm.save().then(() =>
    frappe
      .call({
        method: METHOD + method,
        args: { name: frm.doc.name },
        freeze: true,
      })
      .then(() => frm.reload_doc())
  );
}

function pick_containers(frm) {
  frappe
    .call({
      method: METHOD + "get_containers",
      args: { name: frm.doc.name },
      freeze: true,
    })
    .then(({ message: rows }) => {
      if (!rows?.length) {
        frappe.msgprint(
          __("TANeSW has no more containers to declare on MRN {0}", [
            frm.doc.mrn,
          ])
        );
        return;
      }

      const dialog = new frappe.ui.Dialog({
        title: __("Add Containers"),
        fields: [
          {
            fieldname: "containers",
            fieldtype: "MultiCheck",
            columns: 3,
            options: rows.map((row) => ({
              label: [row.cntrNo, row.cntrSizeCd, row.blNo || row.mblNo]
                .filter(Boolean)
                .join(" · "),
              value: row.cntrNo,
            })),
          },
        ],
        primary_action_label: __("Add"),
        primary_action({ containers }) {
          const picked = rows.filter((row) => containers.includes(row.cntrNo));
          frappe
            .call({
              method: METHOD + "add_containers",
              args: { name: frm.doc.name, rows: picked },
              freeze: true,
            })
            .then(() => {
              dialog.hide();
              frm.reload_doc();
            });
        },
      });
      dialog.show();
    });
}

function start_change(frm, change_type) {
  frappe
    .call({
      method: "icd_tz.tanesw.api.declaration_change.start_change",
      args: { declaration: frm.doc.name, change_type },
      freeze: true,
    })
    .then(({ message: name }) =>
      frappe.set_route("Form", "Transfer Declaration Change", name)
    );
}
