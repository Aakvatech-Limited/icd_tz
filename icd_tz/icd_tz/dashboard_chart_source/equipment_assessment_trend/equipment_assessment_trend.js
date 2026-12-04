frappe.provide("frappe.dashboards.chart_sources");

frappe.dashboards.chart_sources["Equipment Assessment Trend"] = {
  method:
    "icd_tz.icd_tz.dashboard_chart_source.equipment_assessment_trend.equipment_assessment_trend.get_data",
  filters: [
    {
      fieldname: "company",
      fieldtype: "Link",
      label: __("Company"),
      options: "Company",
    },
    { fieldname: "from_date", fieldtype: "Date", label: __("From Date") },
    { fieldname: "to_date", fieldtype: "Date", label: __("To Date") },
  ],
};
