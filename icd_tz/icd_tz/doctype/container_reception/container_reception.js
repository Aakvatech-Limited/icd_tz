// Copyright (c) 2024, elius mgani and contributors
// For license information, please see license.txt

frappe.ui.form.on("Container Reception", {
  setup: (frm) => {
    frm.trigger("get_places_of_destination");
  },
  refresh: (frm) => {
    frm.trigger("set_queries");
    frm.trigger("show_tanesw_carry_in");
  },
  show_tanesw_carry_in: (frm) => {
    // a carry-in TANeSW refused would otherwise show only in the Error Log
    if (frm.doc.docstatus !== 1) return;

    frappe.call({
      method: "icd_tz.tanesw.api.carry_in.get_reception_status",
      type: "GET",
      args: { container_reception: frm.doc.name },
      callback: (r) => {
        const record = r.message;
        if (
          !record ||
          !["Failed", "Waiting for TANeSW"].includes(record.status)
        )
          return;

        const failed = record.status === "Failed";
        const message = failed
          ? __(
              "The carry-in of this container was not reported to TANeSW: {0}. A TANeSW user can send it again from Carryin Record {1}.",
              [frappe.utils.escape_html(record.message || ""), record.name]
            )
          : __(
              "TANeSW did not answer: the carry-in of this container is sent again automatically."
            );
        frm.dashboard.set_headline_alert(message, failed ? "red" : "orange");
      },
    });
  },
  onload: (frm) => {
    if (!frm.doc.company) {
      frm.set_value("company", frappe.defaults.get_user_default("Company"));
    }

    frm.trigger("set_queries");
    frm.trigger("get_places_of_destination");
  },
  set_queries: (frm) => {
    frm.set_query("movement_order", () => {
      return {
        filters: {
          docstatus: 1,
          status: ["!=", "Received"],
          container_no: ["is", "set"],
        },
      };
    });
    frm.set_query("cleck", () => {
      return {
        filters: {
          status: "Active",
        },
      };
    });
    frm.set_query("security_officer", () => {
      return {
        filters: {
          disabled: 0,
        },
      };
    });
    frm.set_query("transporter", () => {
      return {
        filters: {
          disabled: 0,
          is_transporter: 1,
        },
      };
    });
    frm.set_query("driver", () => {
      return {
        filters: {
          status: "Active",
          vehicle_owner: frm.doc.transporter,
        },
      };
    });
    frm.set_query("truck", () => {
      return {
        filters: {
          disabled: 0,
          vehicle_owner: frm.doc.transporter,
        },
      };
    });
    frm.set_query("trailer", () => {
      return {
        filters: {
          disabled: 0,
          vehicle_owner: frm.doc.transporter,
        },
      };
    });
  },
  container_no: (frm) => {
    frm.trigger("get_places_of_destination");

    if (frm.doc.manifest && frm.doc.container_no) {
      frappe.call({
        method:
          "icd_tz.icd_tz.doctype.container_reception.container_reception.get_container_details",
        args: {
          manifest: frm.doc.manifest,
          container_no: frm.doc.container_no,
        },
        callback: (r) => {
          if (r.message) {
            let data = r.message;

            frm.set_value("size", data.container_size);
            frm.set_value("volume", data.volume);
            frm.set_value("volume", data.volume);
            frm.set_value("weight", data.weight);
            frm.set_value("weight_unit", data.weight_unit);
            frm.set_value("seal_no_1", data.seal_no1);
            frm.set_value("seal_no_2", data.seal_no2);
            frm.set_value("seal_no_3", data.seal_no3);
            frm.set_value("abbr_for_destination", data.abbr_for_destination);
            frm.set_value("place_of_destination", data.place_of_destination);
            frm.set_value(
              "country_of_destination",
              data.country_of_destination
            );

            frm.refresh_fields();
          }
        },
      });
    }
    if (frm.doc.container_no) {
      if (frm.doc.cargo_type == "Local") {
        frm.set_value("place_of_destination", "Local");
        frm.set_value("country_of_destination", "Tanzania");
        frm.refresh_field("place_of_destination");
        frm.refresh_field("country_of_destination");
      }
    }
  },
  container_location: (frm) => {
    frm.trigger("get_places_of_destination");
  },
  get_places_of_destination: (frm) => {
    frappe.call({
      method:
        "icd_tz.icd_tz.doctype.container.container.get_place_of_destination",
      args: { company: frm.doc.company },
      callback: (r) => {
        if (r.message) {
          frm.set_df_property("place_of_destination", "options", r.message);
          frm.refresh_field("place_of_destination");
        }
      },
    });
  },
  update_ship_dc_date: (frm) => {
    frappe.prompt(
      [
        {
          fieldname: "new_ship_dc_date",
          fieldtype: "Date",
          label: "Correct Ship D/C Date",
          reqd: 1,
          default: frm.doc.ship_dc_date,
        },
      ],
      (values) => {
        frappe.call({
          method:
            "icd_tz.icd_tz.doctype.container_reception.container_reception.update_ship_dc_date",
          args: {
            container_reception: frm.doc.name,
            new_ship_dc_date: values.new_ship_dc_date,
          },
          freeze: true,
          freeze_message: __("Updating Ship D/C Date..."),
          callback: () => {
            frm.reload_doc();
          },
        });
      },
      __("Update Ship D/C Date"),
      __("Update")
    );
  },
});
