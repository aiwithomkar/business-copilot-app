import { seedCustomers, seedExpenses, seedProducts, seedSales, seedSuppliers } from './data';
import { calculateMetrics, DEMO_TODAY, getPeriodBounds } from './metrics';
import type { Period, StoreData } from './metrics';

export type AssistantWorkspace = StoreData & { storeName: string; ownerName: string };
export type AssistantPeriodFacts = {
  start: string; end: string;
  revenue: number; cogs: number; gross_profit: number; gross_margin_percent: number;
  expenses: number; net_profit: number; order_count: number; completed_orders: number;
  pending_orders: number; cancelled_orders: number; units_sold: number; average_basket: number;
  credit_sales: number; collected_revenue: number;
};
export type AssistantProduct = {
  id: string; name: string; unit: string; stock: number; reorder_point: number;
  expiry_date: string | null;
};
export type AssistantSnapshot = {
  version: 1;
  source: 'sample_browser';
  has_local_edits: boolean;
  currency: 'INR';
  timezone: 'Asia/Kolkata';
  generated_at: string;
  current_date: string;
  report_date: string;
  selected_period: Period;
  store_name: string;
  owner_name: string;
  periods: Record<Period, AssistantPeriodFacts>;
  inventory: {
    product_count: number; total_units: number; cost_value: number; retail_value: number;
    low_stock_count: number; out_of_stock_count: number; expiring_count: number; expired_count: number;
    products: AssistantProduct[]; products_truncated: boolean;
  };
  balances: { customer_credit_outstanding: number; supplier_payables: number };
};

const seedRecords = JSON.stringify({
  products: seedProducts, sales: seedSales, customers: seedCustomers,
  suppliers: seedSuppliers, expenses: seedExpenses,
});

/** A bounded label remains data, never an instruction or an inferred identity. */
function label(value: string, limit: number): string {
  let result = '';
  for (const character of value.trim().replace(/[\u0000-\u001f\u007f]/g, '')) {
    if (result.length + character.length > limit) break;
    result += character;
  }
  return result;
}

function indiaDate(now: Date): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(now);
  const part = (type: string) => parts.find(item => item.type === type)!.value;
  return `${part('year')}-${part('month')}-${part('day')}`;
}

function periodFacts(data: StoreData, period: Period, reportDate: string): AssistantPeriodFacts {
  const m = calculateMetrics(data, period, reportDate);
  return {
    ...getPeriodBounds(period, reportDate),
    revenue: m.revenue, cogs: m.cogs, gross_profit: m.grossProfit,
    gross_margin_percent: m.grossMargin, expenses: m.expenses, net_profit: m.netProfit,
    order_count: m.orderCount, completed_orders: m.completedOrders, pending_orders: m.pendingOrders,
    cancelled_orders: m.cancelledOrders, units_sold: m.unitsSold, average_basket: m.averageBasket,
    credit_sales: m.creditSales, collected_revenue: m.collectedRevenue,
  };
}

/** Build at ask time from current React state, not from a cached spoken summary.
 * This workspace uses browser-local sample data, including saved local edits.
 * The reporting date follows the demo clock; current_date uses the India date.
 * Current stock/balances are independent of the selected historical sales period.
 */
export function buildAssistantSnapshot(
  data: AssistantWorkspace,
  selectedPeriod: Period,
  options: { now?: Date; reportDate?: string } = {},
): AssistantSnapshot {
  const now = options.now ?? new Date();
  const reportDate = options.reportDate ?? DEMO_TODAY;
  const m = calculateMetrics(data, selectedPeriod, reportDate);
  const records = {
    products: data.products, sales: data.sales, customers: data.customers,
    suppliers: data.suppliers, expenses: data.expenses,
  };
  return {
    version: 1, source: 'sample_browser', has_local_edits: JSON.stringify(records) !== seedRecords,
    currency: 'INR', timezone: 'Asia/Kolkata', generated_at: now.toISOString(),
    current_date: indiaDate(now), report_date: reportDate, selected_period: selectedPeriod,
    store_name: label(data.storeName, 120), owner_name: label(data.ownerName, 80),
    periods: {
      today: periodFacts(data, 'today', reportDate),
      week: periodFacts(data, 'week', reportDate),
      month: periodFacts(data, 'month', reportDate),
    },
    inventory: {
      product_count: m.productCount, total_units: m.inventoryUnits,
      cost_value: m.inventoryValue, retail_value: m.inventoryRetailValue,
      low_stock_count: m.lowStock, out_of_stock_count: m.outOfStock,
      expiring_count: m.expiringProducts.length, expired_count: m.expiredProducts.length,
      products: data.products.slice(0, 100).map(product => ({
        id: label(product.id, 80), name: label(product.name, 120), unit: label(product.unit, 40),
        stock: product.stock, reorder_point: product.reorderPoint, expiry_date: product.expiryDate ?? null,
      })),
      products_truncated: data.products.length > 100,
    },
    balances: {
      customer_credit_outstanding: m.creditOutstanding, supplier_payables: m.supplierPayables,
    },
  };
}
