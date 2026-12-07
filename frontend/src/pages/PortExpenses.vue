<template>
  <div class="mx-auto max-w-7xl p-4">
    <div
      class="relative overflow-hidden rounded-lg border border-gray-300 bg-white shadow-sm"
      :aria-busy="view.loading"
    >
      <div
        v-if="view.loading"
        class="absolute inset-0 z-10 flex cursor-wait items-center justify-center bg-white/60"
      >
        <LoadingIndicator class="h-6 w-6 text-gray-600" />
      </div>
      <div
        class="flex items-center justify-between gap-4 border-b border-gray-200 px-4 py-3"
      >
        <h1 class="text-base font-semibold">Port Expenses</h1>
        <div class="flex gap-2">
          <Button theme="gray" :loading="view.loading" @click="reload"
            >Refresh</Button
          >
          <Button
            variant="solid"
            :disabled="!canCreate"
            :loading="purchaseOrder.loading"
            @click="createOrder"
          >
            Create Purchase Order
          </Button>
        </div>
      </div>

      <ExpenseFilters
        :company="company"
        :manifest="manifest"
        :buyingPriceList="buyingPriceList"
        :supplier="supplier"
        :port="view.data?.port"
        :vesselName="view.data?.vessel_name"
        :currency="view.data?.currency"
        @update:company="onCompanyChange"
        @update:manifest="onManifestChange"
        @update:buyingPriceList="onPriceListChange"
        @update:supplier="(value) => (supplier = value)"
      />

      <ExpenseSummary
        v-if="view.data"
        :summary="view.data.summary"
        :fetching="dischargeFetch.loading"
        @fetch-discharge-dates="fetchDischargeDates"
      />

      <div
        v-if="draftOrders.length"
        class="border-b border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800"
      >
        Draft Purchase Order
        <a
          v-for="(order, index) in draftOrders"
          :key="order"
          :href="`/app/purchase-order/${encodeURIComponent(order)}`"
          class="font-semibold underline"
          >{{ order }}<span v-if="index < draftOrders.length - 1">, </span></a
        >
        already covers this manifest or some of its containers. Submit or delete
        it before creating another.
      </div>

      <div
        v-if="unmarkedMoves.length"
        class="border-b border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700"
      >
        <p>
          TANeSW moved these containers, but their ICD Container is not updated
          yet. Leave them out of the order, or Refresh in a few minutes.
        </p>
        <div class="mt-2 flex flex-wrap gap-2">
          <Badge
            v-for="move in unmarkedMoves"
            :key="move.container_no"
            theme="red"
            :label="`${move.container_no} · ${move.label} to ${move.went_to}`"
          />
        </div>
      </div>

      <div
        v-if="errorMessage"
        class="border-b border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700"
      >
        {{ errorMessage }}
      </div>

      <div v-if="!manifest" class="px-4 py-12 text-center text-gray-500">
        Select a manifest to see what is owed at the port
      </div>

      <ExpenseTable
        v-else
        :rows="view.data?.rows || []"
        :currency="view.data?.currency"
        :openRow="openRow"
        :containers="rowContainers.data || []"
        :loadingContainers="rowContainers.loading"
        @open="toggleOpenRow"
      />
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import { LoadingIndicator } from "frappe-ui";

import ExpenseFilters from "@/components/ExpenseFilters.vue";
import ExpenseSummary from "@/components/ExpenseSummary.vue";
import ExpenseTable from "@/components/ExpenseTable.vue";
import {
  createDischargeFetch,
  createExpenseView,
  createPurchaseOrder,
  createRowContainers,
  isBillable,
} from "@/data/portExpenses";

const route = useRoute();

// a manifest opened from its form sets the company from the manifest itself
const company = ref(route.params.manifest ? "" : window.default_company || "");
const manifest = ref(route.params.manifest || "");
const buyingPriceList = ref("");
const supplier = ref("");
const openRow = ref("");
const errorMessage = ref("");

const view = createExpenseView();
const rowContainers = createRowContainers();
const purchaseOrder = createPurchaseOrder();
const dischargeFetch = createDischargeFetch();

// every billable row is ordered, so there is nothing for the user to tick
const billableRows = computed(() => (view.data?.rows || []).filter(isBillable));

// a draft order already covering this manifest would be refused, so do not offer it
const draftOrders = computed(() => view.data?.draft_purchase_orders || []);

const unmarkedMoves = computed(() => view.data?.unmarked_moves || []);

const canCreate = computed(() =>
  Boolean(
    manifest.value &&
      supplier.value &&
      billableRows.value.length &&
      !draftOrders.value.length &&
      !view.loading
  )
);

onMounted(() => {
  if (manifest.value) {
    reload();
  }
});

function reload() {
  // the page is frozen until a refresh ends, so a second click cannot start another
  if (!manifest.value || view.loading) {
    return;
  }

  errorMessage.value = "";
  openRow.value = "";
  rowContainers.reset();

  view.submit(
    {
      manifest: manifest.value,
      company: company.value || undefined,
      buying_price_list: buyingPriceList.value || undefined,
    },
    {
      onSuccess: (data) => {
        company.value = data.company;
        buyingPriceList.value = data.buying_price_list;
      },
      onError: (error) => {
        errorMessage.value = readError(error);
      },
    }
  );
}

// another company has other manifests and another default price list
function onCompanyChange(value) {
  company.value = value;
  manifest.value = "";
  buyingPriceList.value = "";
  errorMessage.value = "";
  openRow.value = "";
  view.reset();
  rowContainers.reset();
}

function onManifestChange(value) {
  manifest.value = value;
  reload();
}

function onPriceListChange(value) {
  buyingPriceList.value = value;
  reload();
}

function toggleOpenRow(row) {
  // one row open at a time, so a long manifest stays readable
  if (openRow.value === row.row_key) {
    openRow.value = "";
    return;
  }

  openRow.value = row.row_key;
  rowContainers.submit({
    manifest: manifest.value,
    company: company.value || undefined,
    criteria_row: row.criteria_row,
    display_qty: row.display_qty,
    buying_price_list: buyingPriceList.value || undefined,
  });
}

function createOrder() {
  errorMessage.value = "";

  purchaseOrder.submit(
    {
      manifest: manifest.value,
      company: company.value || undefined,
      buying_price_list: buyingPriceList.value,
      supplier: supplier.value,
      criteria_rows: JSON.stringify(
        billableRows.value.map((row) => row.criteria_row)
      ),
    },
    {
      onSuccess: (name) => {
        window.location.href = `/app/purchase-order/${encodeURIComponent(
          name
        )}`;
      },
      onError: (error) => {
        errorMessage.value = readError(error);
      },
    }
  );
}

function fetchDischargeDates() {
  dischargeFetch.submit(
    { manifest: manifest.value },
    { onError: (error) => (errorMessage.value = readError(error)) }
  );
}

function readError(error) {
  return error?.messages?.join(" ") || error?.message || "Something went wrong";
}
</script>
