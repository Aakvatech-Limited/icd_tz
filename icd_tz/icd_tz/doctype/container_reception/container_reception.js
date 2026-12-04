// Copyright (c) 2024, elius mgani and contributors
// For license information, please see license.txt

frappe.ui.form.on("Container Reception", {
  setup: (frm) => {
    frm.trigger("get_places_of_destination");
  },
  refresh: (frm) => {
    frm.trigger("set_queries");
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


// Equipment condition is independent of the cargo inspection transaction.
const reception_surfaces = ["Top", "Bottom", "Front", "Rear", "Right Side", "Left Side"];

async function reception_condition_default(frm) {
  if (!frm.is_new() || !frm.doc.company || frm.doc.equipment_condition_policy) return;
  const company = frm.doc.company;
  const result = await frappe.call({
    method: "icd_tz.icd_tz.doctype.container_reception.container_reception.get_equipment_condition_default",
    args: { company },
  });
  if (frm.doc.company !== company || frm.doc.equipment_condition_policy) return;
  await frm.set_value({
    equipment_condition_required: result.message ? 1 : 0,
    equipment_condition_policy: result.message ? "Mandatory" : "Optional",
  });
}

function render_reception_condition(frm) {
  const wrapper = frm.fields_dict.equipment_condition_diagram.$wrapper.empty();
  const editable = frm.doc.docstatus === 0 && frm.perm?.[0]?.write;
  const ns = "http://www.w3.org/2000/svg";
  const grid = $("<div>").css({
    display: "grid",
    gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
    gap: "12px",
  }).appendTo(wrapper);
  $("<p>").text(__("Select a surface to mark a defect. Edit measurements, severity and evidence in the table below.")).prependTo(wrapper);
  for (const surface of reception_surfaces) {
    const panel = $("<div>").css({border: "1px solid var(--border-color)", padding: "8px"}).appendTo(grid);
    $("<strong>").text(__(surface)).appendTo(panel);
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 300 120");
    svg.setAttribute("width", "100%");
    svg.style.cursor = editable ? "crosshair" : "default";
    panel.append(svg);
    function shape(tag, attrs) {
      const node = document.createElementNS(ns, tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      svg.appendChild(node);
      return node;
    }
    const end = ["Front", "Rear"].includes(surface);
    const left = end ? 110 : 10;
    const width = end ? 80 : 280;
    shape("rect", {x:left,y:10,width,height:100,fill:"#dce5ed",stroke:"#64748b"});
    for (let x=left+10; x<left+width; x+=12) {
      shape("line",{x1:x,y1:14,x2:x,y2:106,stroke:"#94a3b8"});
    }
    for (const row of frm.doc.equipment_defects || []) {
      if (row.surface !== surface) continue;
      const cx = left + row.position_x * width;
      const cy = 10 + row.position_y * 100;
      shape("circle",{cx,cy,r:9,fill:"#b91c1c",stroke:"white"});
      const label=shape("text",{x:cx,y:cy+3,fill:"white","font-size":9,"text-anchor":"middle","pointer-events":"none"});
      label.textContent=row.idx;
    }
    if (!editable) continue;
    svg.addEventListener("click", (event) => {
      const point=svg.createSVGPoint();
      point.x=event.clientX;
      point.y=event.clientY;
      const pos=point.matrixTransform(svg.getScreenCTM().inverse());
      const x=(pos.x-left)/width;
      const y=(pos.y-10)/100;
      if (x<0 || x>1 || y<0 || y>1) return;
      frappe.prompt([
        {fieldname:"condition",fieldtype:"Link",options:"Container State",label:__("Condition"),reqd:1},
        {fieldname:"severity",fieldtype:"Select",options:"\nMinor\nMajor\nCritical",label:__("Severity")},
        {fieldname:"remarks",fieldtype:"Small Text",label:__("Remarks")},
      ], (values) => {
        frm.add_child("equipment_defects", {...values,surface,position_x:x,position_y:y});
        frm.refresh_field("equipment_defects");
        frm.set_value("equipment_condition_completed",0);
        render_reception_condition(frm);
      }, __("Record Equipment Defect"), __("Add"));
    });
  }
}

frappe.ui.form.on("Container Reception", {
  async onload(frm) {
    await reception_condition_default(frm);
  },
  async company(frm) {
    if (frm.is_new()) {
      await frm.set_value("equipment_condition_policy", "");
      await reception_condition_default(frm);
    }
  },
  refresh(frm) {
    render_reception_condition(frm);
  },
  equipment_condition_required(frm) {
    frm.toggle_reqd("equipment_condition_exception",
      frm.doc.equipment_condition_policy === "Mandatory" && !frm.doc.equipment_condition_required);
  },
});
frappe.ui.form.on("Container Reception Defect", {
  equipment_defects_add(frm) { render_reception_condition(frm); },
  equipment_defects_remove(frm) {
    frm.set_value("equipment_condition_completed", 0);
    render_reception_condition(frm);
  },
  surface(frm) { render_reception_condition(frm); },
  position_x(frm) { render_reception_condition(frm); },
  position_y(frm) { render_reception_condition(frm); },
  condition(frm) { render_reception_condition(frm); },
});
