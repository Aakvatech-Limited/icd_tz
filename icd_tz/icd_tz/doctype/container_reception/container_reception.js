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

// Equipment condition is independent of the cargo inspection transaction.
const reception_surfaces = [
  "Top",
  "Bottom",
  "Front",
  "Rear",
  "Right Side",
  "Left Side",
];

async function reception_condition_default(frm) {
  if (!frm.is_new() || !frm.doc.company || frm.doc.equipment_condition_policy)
    return;
  const company = frm.doc.company;
  const result = await frappe.call({
    method:
      "icd_tz.icd_tz.doctype.container_reception.container_reception.get_equipment_condition_default",
    args: { company },
  });
  if (frm.doc.company !== company || frm.doc.equipment_condition_policy) return;
  await frm.set_value({
    equipment_condition_required: result.message.required,
    equipment_condition_policy: result.message.required
      ? "Mandatory"
      : "Optional",
    equipment_inspection_criteria: result.message.criteria,
  });
}

async function render_reception_condition(frm) {
  const wrapper = frm.fields_dict.equipment_condition_diagram.$wrapper;
  const size = frm.doc.size || "";
  const render = Symbol();
  frm.equipment_viewer_render = render;
  if (
    frm.equipment_viewer &&
    frm.equipment_viewer.size === size &&
    frm.equipment_viewer.name === frm.doc.name &&
    wrapper[0].contains(frm.equipment_viewer.svg) &&
    frm.equipment_viewer.editable ===
      (frm.doc.docstatus === 0 && Boolean(frm.perm?.[0]?.write))
  ) {
    frm.equipment_viewer.draw();
    return;
  }
  const [, { message: scene }] = await Promise.all([
    frappe.require("/assets/icd_tz/js/reception_equipment_viewer.js"),
    frappe.call({
      method:
        "icd_tz.icd_tz.doctype.container_reception.container_reception.get_equipment_view",
      args: { size },
    }),
  ]);
  if (frm.equipment_viewer_render !== render) return;
  wrapper.empty();
  const editable = frm.doc.docstatus === 0 && Boolean(frm.perm?.[0]?.write);
  const toolbar = $("<div>")
    .addClass("d-flex flex-wrap align-items-center")
    .css("gap", "8px")
    .appendTo(wrapper);
  const mode = $("<select>")
    .addClass("form-control input-sm")
    .css("width", "auto")
    .attr("aria-label", __("Annotation tool"))
    .appendTo(toolbar);
  for (const kind of [
    "Rotate",
    "Pan",
    "Point",
    "Rectangle",
    "Ellipse",
    "Polygon",
    "Move",
  ]) {
    $("<option>").val(kind).text(__(kind)).appendTo(mode);
  }
  if (!editable) mode.find("option").slice(2).remove();
  const face = $("<select>")
    .addClass("form-control input-sm")
    .css("width", "auto")
    .attr("aria-label", __("Focus on a surface"))
    .appendTo(toolbar);
  $("<option>").val("").text(__("Focus on a surface")).appendTo(face);
  for (const surface of reception_surfaces)
    $("<option>").val(surface).text(__(surface)).appendTo(face);

  function button(label, action) {
    return $("<button type='button'>")
      .addClass("btn btn-default btn-sm")
      .text(__(label))
      .appendTo(toolbar)
      .on("click", action);
  }

  let pending = [];
  let pendingSurface;
  let moving;
  function clear() {
    pending = [];
    pendingSurface = null;
    moving = null;
  }

  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 520 330");
  svg.setAttribute("tabindex", "0");
  svg.setAttribute(
    "aria-label",
    __("Rotatable container. Use arrow keys to rotate.")
  );
  $(svg).css({
    width: "100%",
    maxHeight: "440px",
    touchAction: "none",
    display: "block",
  });
  $("<p>")
    .addClass("text-muted small")
    .text(
      editable
        ? __(
            "Drag to rotate. Select a tool to mark a face. Drag a marker in Move mode. Use the defect table for measurements and evidence."
          )
        : __("Drag to rotate or choose a surface to view recorded defects.")
    )
    .appendTo(wrapper);
  wrapper.append(svg);

  function defect_fields(row = {}) {
    return [
      {
        fieldname: "condition",
        fieldtype: "Link",
        options: "Container State",
        label: __("Condition"),
        default: row.condition,
        reqd: 1,
      },
      {
        fieldname: "severity",
        fieldtype: "Select",
        options: "\nMinor\nMajor\nCritical",
        label: __("Severity"),
        default: row.severity,
      },
      {
        fieldname: "remarks",
        fieldtype: "Small Text",
        label: __("Remarks"),
        default: row.remarks,
      },
    ];
  }

  function add(surface, kind, points) {
    clear();
    if (
      ["Rectangle", "Ellipse"].includes(kind) &&
      points[0].some(
        (value, axis) => Math.abs(value - points[1][axis]) < 0.000001
      )
    ) {
      frappe.show_alert(
        __("Select two corners with nonzero width and height.")
      );
      return;
    }
    frappe.prompt(
      defect_fields(),
      async (values) => {
        frm.add_child("equipment_defects", {
          ...values,
          surface,
          annotation_type: kind,
          annotation_geometry: JSON.stringify(points),
          position_x: points[0][0],
          position_y: points[0][1],
        });
        await frm.set_value("equipment_condition_completed", 0);
        frm.refresh_field("equipment_defects");
        viewer.draw();
      },
      __("Record Equipment Defect"),
      __("Add")
    );
  }

  const viewer = new icd_tz.reception.EquipmentViewer(
    svg,
    scene,
    {
      rows: () => frm.doc.equipment_defects || [],
      pending: (surface) => (pendingSurface === surface ? pending : []),
      mode: () => mode.val(),
      add,
      selectMove(row) {
        moving = row;
        frappe.show_alert(
          __("Select the new marker location on {0}.", [__(row.surface)])
        );
      },
      select(surface, kind, point) {
        if (kind === "Move") {
          if (!moving || moving.surface !== surface) return;
          const points = viewer.geometry(moving);
          const translated = points.map((vertex) =>
            vertex.map((value, axis) => value + point[axis] - points[0][axis])
          );
          if (
            translated.some((vertex) =>
              vertex.some((value) => value < 0 || value > 1)
            )
          ) {
            frappe.show_alert(
              __("The annotation must remain inside the surface.")
            );
            return;
          }
          this.saveMove(moving, translated);
          moving = null;
          return;
        }
        if (pendingSurface !== surface) clear();
        pendingSurface = surface;
        if (pending.length >= 100) return;
        pending.push(point.map((value) => Math.max(0, Math.min(1, value))));
        if (
          kind === "Point" ||
          (["Rectangle", "Ellipse"].includes(kind) && pending.length === 2)
        ) {
          add(surface, kind, pending.slice());
        }
      },
      edit(row) {
        frappe.prompt(
          defect_fields(row),
          async (values) => {
            await frappe.model.set_value(row.doctype, row.name, values);
            viewer.draw();
          },
          __("Edit Equipment Defect"),
          __("Update")
        );
      },
      async saveMove(row, points) {
        await frappe.model.set_value(row.doctype, row.name, {
          position_x: points[0][0],
          position_y: points[0][1],
          annotation_geometry: JSON.stringify(points),
        });
        await frm.set_value("equipment_condition_completed", 0);
        viewer.draw();
      },
    },
    editable
  );
  Object.assign(viewer, { name: frm.doc.name, size });
  frm.equipment_viewer = viewer;
  face.on("change", () => {
    if (face.val()) viewer.focus(face.val());
  });
  button("Zoom in", () => viewer.magnify(1.25));
  button("Zoom out", () => viewer.magnify(0.8));
  button("Reset view", () => {
    face.val("");
    viewer.reset();
  });
  const finish = button("Finish polygon", () => {
    if (pending.length >= 3) add(pendingSurface, "Polygon", pending.slice());
    viewer.draw();
  });
  const cancel = button("Clear selection", () => {
    clear();
    viewer.draw();
  });
  mode
    .on("change", () => {
      clear();
      finish.toggle(editable && mode.val() === "Polygon");
      cancel.toggle(editable && !["Rotate", "Pan"].includes(mode.val()));
      svg.style.cursor = ["Rotate", "Pan"].includes(mode.val())
        ? "grab"
        : "crosshair";
      viewer.draw();
    })
    .trigger("change");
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
  size(frm) {
    render_reception_condition(frm);
  },
  refresh(frm) {
    render_reception_condition(frm);
  },
});
frappe.ui.form.on("Container Reception Defect", {
  equipment_defects_add(frm) {
    render_reception_condition(frm);
  },
  equipment_defects_remove(frm) {
    frm.set_value("equipment_condition_completed", 0);
    render_reception_condition(frm);
  },
  surface(frm) {
    render_reception_condition(frm);
  },
  position_x(frm) {
    render_reception_condition(frm);
  },
  position_y(frm) {
    render_reception_condition(frm);
  },
  condition(frm) {
    render_reception_condition(frm);
  },
  severity(frm) {
    render_reception_condition(frm);
  },
  annotation_geometry(frm) {
    render_reception_condition(frm);
  },
  annotation_type(frm) {
    render_reception_condition(frm);
  },
});
