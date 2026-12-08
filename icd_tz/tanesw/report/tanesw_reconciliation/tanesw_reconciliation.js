frappe.query_reports["TANeSW Reconciliation"] = {
  filters: [
    {
      fieldname: "company",
      label: __("Company"),
      fieldtype: "Link",
      options: "Company",
      default: frappe.defaults.get_user_default("Company"),
      reqd: 1,
    },
    {
      fieldname: "anomaly",
      label: __("Anomaly"),
      fieldtype: "Select",
      options: [
        "",
        "Delivered on TANeSW (Not in ERP)",
        "Delivered Unbilled (Leakage)",
        "Delivered Invoiced Unpaid",
        "Diverted to Other ICD",
        "Diverted Transit (Border)",
        "Ghost Yard Arrival",
        "Pending Submit",
        "Stranded at Port",
        "Not on TANeSW",
      ],
    },
  ],
};
