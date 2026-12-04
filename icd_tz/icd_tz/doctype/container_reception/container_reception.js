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

async function render_reception_condition(frm) {
  if (!frm.equipment_scene_catalog) {
    frm.equipment_scene_catalog = (await frappe.call("icd_tz.icd_tz.doctype.container_reception.container_reception.get_equipment_scene_catalog")).message;
  }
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
    svg.setAttribute("viewBox", "0 0 320 190");
    svg.setAttribute("width", "100%");
    svg.style.cursor = editable ? "crosshair" : "default";
    panel.append(svg);
    function shape(tag, attrs) {
      const node = document.createElementNS(ns, tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      svg.appendChild(node);
      return node;
    }
    const scene = frm.equipment_scene_catalog[/40|45/.test(frm.doc.size || "") ? "40" : "20"][surface];
    const {origin, u, v, depth} = scene;
    const xy = ([x,y]) => origin.map((n,i) => n + x*u[i] + y*v[i]);
    const corners = [[0,0],[1,0],[1,1],[0,1]].map(xy);
    const [a,b,c,d] = corners;
    const shifted = p => p.map((n,i) => n+depth[i]);
    const poly = (points,fill,stroke="#475569",opacity=1) => shape("polygon",{
      points:points.map(p=>p.join(",")).join(" "),fill,stroke,"fill-opacity":opacity,"stroke-width":1.5,
    });
    const edge = depth[0]<0 ? [a,d] : [b,c];
    const top = depth[1]>0 ? [d,c] : [a,b];
    poly([...top,shifted(top[1]),shifted(top[0])],"#aab9c8");
    poly([...edge,shifted(edge[1]),shifted(edge[0])],"#8295a7");
    poly(corners,"#dce5ed");
    for(let i=1;i<13;i++){
      shape("polyline",{points:[xy([i/13,.05]),xy([i/13,.95])].map(p=>p.join(",")).join(" "),stroke:"#9aaabc",fill:"none"});
    }
    for (const row of frm.doc.equipment_defects || []) {
      if (row.surface !== surface) continue;
      let points;
      try { points = JSON.parse(row.annotation_geometry || "[]"); } catch { points = []; }
      if (!Array.isArray(points) || !points.length) points=[[row.position_x,row.position_y]];
      const [cx,cy] = xy(points[0]);
      const color = {Minor:"#b7791f",Major:"#c45d16",Critical:"#b91c1c"}[row.severity] || "#475569";
      let outline = [];
      if (points.length===2 && ["Rectangle","Ellipse"].includes(row.annotation_type)) {
        const [[a,b],[c,d]]=points;
        outline=row.annotation_type==="Rectangle" ? [[a,b],[c,b],[c,d],[a,d]] :
          Array.from({length:32},(_,i)=>[(a+c)/2+(c-a)/2*Math.cos(i*Math.PI/16),(b+d)/2+(d-b)/2*Math.sin(i*Math.PI/16)]);
      } else if (row.annotation_type==="Polygon") outline=points;
      const marker = outline.length ? poly(outline.map(xy),color,color,.2) : null;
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
      const dx0=pos.x-origin[0], dy0=pos.y-origin[1];
      const det=u[0]*v[1]-u[1]*v[0];
      const x=(dx0*v[1]-dy0*v[0])/det;
      const y=(u[0]*dy0-u[1]*dx0)/det;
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
  size(frm) { render_reception_condition(frm); },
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
