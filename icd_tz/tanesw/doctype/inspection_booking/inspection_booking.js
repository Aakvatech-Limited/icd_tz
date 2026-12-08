frappe.ui.form.on("Inspection Booking", {
  refresh(frm) {
    const open = (frm.doc.containers || []).filter(
      (row) => row.container_id && !row.in_yard_container_booking
    );
    if (!open.length) return;

    frm.add_custom_button(__("Create In Yard Container Booking"), () => {
      if (open.length === 1) return make_yard_booking(frm, open[0]);

      frappe.prompt(
        {
          fieldname: "container_no",
          fieldtype: "Select",
          label: __("Container"),
          options: open.map((row) => row.container_no),
          reqd: 1,
        },
        ({ container_no }) =>
          make_yard_booking(
            frm,
            open.find((row) => row.container_no === container_no)
          ),
        __("Create In Yard Container Booking")
      );
    });
  },
});

function make_yard_booking(frm, row) {
  frappe.new_doc("In Yard Container Booking", {
    company: frm.doc.company,
    container_id: row.container_id,
    inspection_date: frm.doc.booking_date,
    inspection_booking: frm.doc.name,
  });
}
