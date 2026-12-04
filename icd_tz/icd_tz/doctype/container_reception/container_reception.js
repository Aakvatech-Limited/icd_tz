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
  const toolbar = $("<div>").appendTo(wrapper);
  const mode = $("<select class=\"form-control input-xs\">").appendTo(toolbar);
  for (const kind of ["Point", "Rectangle", "Ellipse", "Polygon", "Move"]) $("<option>").val(kind).text(__(kind)).appendTo(mode);
  let pending = [];
  let pendingSurface = null;
  let moving = null;
  const finish = $("<button type=\"button\" class=\"btn btn-default btn-xs\">").text(__("Finish polygon")).appendTo(toolbar);
  $("<button type=\"button\" class=\"btn btn-default btn-xs\">").text(__("Reset selection")).appendTo(toolbar).on("click", () => render_reception_condition(frm));
  mode.on("change", () => { pending = []; pendingSurface = null; moving = null; });
  if (!editable) toolbar.hide();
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
    const width = end ? 80 : (/40|45/.test(frm.doc.size || "") ? 280 : 220);
    shape("rect", {x:left,y:10,width,height:100,fill:"#dce5ed",stroke:"#64748b"});
    for (let x=left+10; x<left+width; x+=12) {
      shape("line",{x1:x,y1:14,x2:x,y2:106,stroke:"#94a3b8"});
    }
    for (const row of frm.doc.equipment_defects || []) {
      if (row.surface !== surface) continue;
      const cx = left + row.position_x * width;
      const cy = 10 + row.position_y * 100;
      let points;
      try { points = JSON.parse(row.annotation_geometry || "[]"); } catch { points = []; }
      const xy = ([x,y]) => [left+x*width,10+y*100];
      const color = row.severity === "Critical" ? "#b91c1c" : "#b45309";
      let marker;
      if (points.length >= 2 && ["Rectangle","Ellipse"].includes(row.annotation_type)) {
        const [a,z] = points.map(xy);
        const w=Math.abs(z[0]-a[0]), h=Math.abs(z[1]-a[1]);
        const x=Math.min(a[0],z[0]), y=Math.min(a[1],z[1]);
        marker = row.annotation_type === "Rectangle"
          ? shape("rect",{x,y,width:w,height:h,fill:color,"fill-opacity":0.2,stroke:color})
          : shape("ellipse",{cx:x+w/2,cy:y+h/2,rx:w/2,ry:h/2,fill:color,"fill-opacity":0.2,stroke:color});
      } else if (row.annotation_type === "Polygon" && points.length >= 3) {
        marker = shape("polygon",{points:points.map(p=>xy(p).join(",")).join(" "),fill:color,"fill-opacity":0.2,stroke:color});
      }
      const dot = shape("circle",{cx,cy,r:9,fill:color,stroke:"white"});
      for (const target of [marker,dot].filter(Boolean)) target.addEventListener("click", (event) => {
        if (!editable) return;
        event.stopPropagation();
        if (mode.val() === "Move") { moving = row; return; }
        frappe.prompt([
          {fieldname:"condition",fieldtype:"Link",options:"Container State",label:__("Condition"),default:row.condition,reqd:1},
          {fieldname:"severity",fieldtype:"Select",options:"\nMinor\nMajor\nCritical",label:__("Severity"),default:row.severity},
          {fieldname:"remarks",fieldtype:"Small Text",label:__("Remarks"),default:row.remarks},
        ], async values => {
          await frappe.model.set_value(row.doctype,row.name,values);
          frm.refresh_field("equipment_defects");
          render_reception_condition(frm);
        }, __("Edit Equipment Defect"), __("Update"));
      });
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
      if (mode.val() === "Move") {
        if (!moving || moving.surface !== surface) return;
        const row=moving;
        let points;
        try { points=JSON.parse(row.annotation_geometry || "[]"); } catch { points=[]; }
        if (!points.length) points=[[row.position_x,row.position_y]];
        const dx=x-row.position_x,dy=y-row.position_y;
        points=points.map(([px,py])=>[px+dx,py+dy]);
        if (points.some(([px,py])=>px<0||px>1||py<0||py>1)) {
          frappe.msgprint(__("The annotation must remain inside the surface."));
          return;
        }
        frappe.model.set_value(row.doctype,row.name,{position_x:x,position_y:y,annotation_geometry:JSON.stringify(points)}).then(()=>{
          frm.set_value("equipment_condition_completed",0);
          render_reception_condition(frm);
        });
        return;
      }
      if (pendingSurface !== surface) pending=[];
      pendingSurface=surface;
      pending.push([x,y]);
      shape("circle",{cx:pos.x,cy:pos.y,r:4,fill:"#2563eb"});
      const kind=mode.val();
      if (kind === "Point" || (["Rectangle","Ellipse"].includes(kind) && pending.length===2)) {
        add_defect(surface,kind,pending.slice());
      }
    });
  }
  finish.on("click", () => {
    if (mode.val() === "Polygon" && pending.length >= 3) add_defect(pendingSurface,"Polygon",pending.slice());
  });
  function add_defect(surface,kind,points) {
    pending=[]; pendingSurface=null;
    frappe.prompt([
      {fieldname:"condition",fieldtype:"Link",options:"Container State",label:__("Condition"),reqd:1},
      {fieldname:"severity",fieldtype:"Select",options:"\nMinor\nMajor\nCritical",label:__("Severity")},
      {fieldname:"remarks",fieldtype:"Small Text",label:__("Remarks")},
    ], values => {
      frm.add_child("equipment_defects",{...values,surface,position_x:points[0][0],position_y:points[0][1],annotation_type:kind,annotation_geometry:JSON.stringify(points)});
      frm.refresh_field("equipment_defects");
      frm.set_value("equipment_condition_completed",0);
      render_reception_condition(frm);
    }, __("Record Equipment Defect"), __("Add"));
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
  annotation_geometry(frm) { render_reception_condition(frm); },
  annotation_type(frm) { render_reception_condition(frm); },
});
