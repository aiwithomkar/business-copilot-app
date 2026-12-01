import type { Customer, Expense, Product, Sale, Supplier } from './data';

export type Period = 'today' | 'week' | 'month';
export const DEMO_TODAY = '2026-11-15';
export function storeDate(now = new Date()): string {
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(now);
  const value = (kind: string) => parts.find(part => part.type === kind)!.value;
  return `${value('year')}-${value('month')}-${value('day')}`;
}
export function storeTimestamp(now = new Date()): string {
  const local = new Date(now.getTime() + 330 * 60 * 1000).toISOString().slice(0, 19);
  return `${local}+05:30`;
}
export type StoreData = { products: Product[]; sales: Sale[]; customers: Customer[]; suppliers: Supplier[]; expenses: Expense[] };
export type DateBounds = { start: string; end: string };
const round = (value: number) => Math.round((value + Number.EPSILON) * 100) / 100;
const dateOnly = (date: string) => date.slice(0, 10);

function addDays(date: string, days: number) {
  const parsed = new Date(`${dateOnly(date)}T12:00:00Z`);
  parsed.setUTCDate(parsed.getUTCDate() + days);
  return parsed.toISOString().slice(0, 10);
}

/** All date comparisons use the date recorded in the store's timezone. */
export function getPeriodBounds(period: Period, today = DEMO_TODAY, previous = false): DateBounds {
  if (period === 'today') {
    const date = previous ? addDays(today, -1) : dateOnly(today);
    return { start: date, end: date };
  }
  if (period === 'week') {
    const end = previous ? addDays(today, -7) : dateOnly(today);
    return { start: addDays(end, -6), end };
  }
  if (!previous) return { start: `${today.slice(0, 7)}-01`, end: dateOnly(today) };
  const parsed = new Date(`${dateOnly(today)}T12:00:00Z`);
  const day = parsed.getUTCDate();
  parsed.setUTCDate(1);
  parsed.setUTCMonth(parsed.getUTCMonth() - 1);
  const start = parsed.toISOString().slice(0, 10);
  const lastDay = new Date(Date.UTC(parsed.getUTCFullYear(), parsed.getUTCMonth() + 1, 0)).getUTCDate();
  parsed.setUTCDate(Math.min(day, lastDay));
  return { start, end: parsed.toISOString().slice(0, 10) };
}

function inBounds(date: string, bounds: DateBounds) {
  return dateOnly(date) >= bounds.start && dateOnly(date) <= bounds.end;
}

export function filterSales(sales: Sale[], period: Period, today = DEMO_TODAY, previous = false) {
  const bounds = getPeriodBounds(period, today, previous);
  return sales.filter(sale => inBounds(sale.date, bounds));
}

export function saleTotal(sale: Sale) {
  return round(sale.items.reduce((sum, item) => sum + item.quantity * item.unitPrice, 0));
}
export function saleCost(sale: Sale) {
  return round(sale.items.reduce((sum, item) => sum + item.quantity * item.unitCost, 0));
}
export function percentageChange(current: number, previous: number): number | null {
  return previous === 0 ? null : round(((current - previous) / previous) * 100);
}

/** Only completed sales recognize revenue and COGS, including credit sales.
 * Expenses are cash outlays recorded in the selected period, not accruals.
 * Inventory, customer credit and supplier payable balances are current snapshots
 * and intentionally do not change when a historical sales period is selected.
 */
export function calculateMetrics(data: StoreData, period: Period, today = DEMO_TODAY) {
  const { products, sales, customers, suppliers, expenses } = data;
  const selected = filterSales(sales, period, today);
  const completed = selected.filter(sale => sale.status === 'Completed');
  const previous = filterSales(sales, period, today, true).filter(sale => sale.status === 'Completed');
  const revenue = round(completed.reduce((sum, sale) => sum + saleTotal(sale), 0));
  const previousRevenue = round(previous.reduce((sum, sale) => sum + saleTotal(sale), 0));
  const cogs = round(completed.reduce((sum, sale) => sum + saleCost(sale), 0));
  const grossProfit = round(revenue - cogs);
  const previousProfit = previous.reduce((sum, sale) => sum + saleTotal(sale) - saleCost(sale), 0);
  const operatingExpenses = round(expenses.filter(expense => inBounds(expense.date, getPeriodBounds(period, today))).reduce((sum, expense) => sum + expense.amount, 0));
  const lowStockProducts = products.filter(product => product.stock <= product.reorderPoint);
  const expiringProducts = products.filter(product => product.stock > 0 && product.expiryDate && product.expiryDate >= today && product.expiryDate <= addDays(today, 7));
  const expiredProducts = products.filter(product => product.stock > 0 && product.expiryDate && product.expiryDate < today);
  const activeCustomerIds = new Set(completed.map(sale => sale.customerId));
  const customerCounts = new Map<string, number>();
  completed.forEach(sale => customerCounts.set(sale.customerId, (customerCounts.get(sale.customerId) || 0) + 1));
  const returningCustomers = [...customerCounts.values()].filter(count => count > 1).length;
  return {
    revenue, revenueChange: percentageChange(revenue, previousRevenue), previousRevenue,
    cogs, grossProfit, grossProfitChange: percentageChange(grossProfit, previousProfit),
    grossMargin: revenue ? round(grossProfit / revenue * 100) : 0,
    expenses: operatingExpenses, netProfit: round(grossProfit - operatingExpenses),
    orderCount: selected.length, completedOrders: completed.length,
    pendingOrders: selected.filter(sale => sale.status === 'Pending').length,
    cancelledOrders: selected.filter(sale => sale.status === 'Cancelled').length,
    ordersChange: percentageChange(completed.length, previous.length),
    averageBasket: completed.length ? round(revenue / completed.length) : 0,
    averageBasketChange: percentageChange(completed.length ? revenue / completed.length : 0, previous.length ? previousRevenue / previous.length : 0),
    unitsSold: completed.reduce((sum, sale) => sum + sale.items.reduce((total, item) => total + item.quantity, 0), 0),
    productCount: products.length, inventoryUnits: products.reduce((sum, product) => sum + product.stock, 0),
    inventoryValue: round(products.reduce((sum, product) => sum + product.stock * product.cost, 0)),
    inventoryRetailValue: round(products.reduce((sum, product) => sum + product.stock * product.price, 0)),
    lowStock: lowStockProducts.length, lowStockProducts,
    outOfStock: products.filter(product => product.stock === 0).length,
    expiringProducts, expiredProducts,
    customerCount: customers.length, activeCustomers: activeCustomerIds.size,
    returningCustomers, repeatCustomerRate: activeCustomerIds.size ? round(returningCustomers / activeCustomerIds.size * 100) : 0,
    creditOutstanding: round(customers.reduce((sum, customer) => sum + customer.creditBalance, 0)),
    creditCustomers: customers.filter(customer => customer.creditBalance > 0).length,
    supplierPayables: round(suppliers.reduce((sum, supplier) => sum + supplier.outstanding, 0)),
    creditSales: round(completed.filter(sale => sale.payment === 'Credit').reduce((sum, sale) => sum + saleTotal(sale), 0)),
    collectedRevenue: round(completed.filter(sale => sale.payment !== 'Credit').reduce((sum, sale) => sum + saleTotal(sale), 0)),
  };
}

export function dailyRevenue(sales: Sale[], period: Period, today = DEMO_TODAY) {
  const bounds = getPeriodBounds(period, today);
  const completed = filterSales(sales, period, today).filter(sale => sale.status === 'Completed');
  if (period === 'today') {
    return Array.from({ length: 12 }, (_, index) => {
      const hour = index + 8;
      const matches = completed.filter(sale => Number(sale.date.slice(11, 13)) === hour);
      return { date: `${today}T${String(hour).padStart(2, '0')}:00:00`, label: `${hour > 12 ? hour - 12 : hour}${hour >= 12 ? 'pm' : 'am'}`, revenue: round(matches.reduce((sum, sale) => sum + saleTotal(sale), 0)), profit: round(matches.reduce((sum, sale) => sum + saleTotal(sale) - saleCost(sale), 0)), orders: matches.length };
    });
  }
  const result = [];
  for (let date = bounds.start; date <= bounds.end; date = addDays(date, 1)) {
    const matches = completed.filter(sale => dateOnly(sale.date) === date);
    const label = new Date(`${date}T12:00:00Z`).toLocaleDateString('en-IN', period === 'week' ? { weekday: 'short', timeZone: 'UTC' } : { day: 'numeric', month: 'short', timeZone: 'UTC' });
    result.push({ date, label, revenue: round(matches.reduce((sum, sale) => sum + saleTotal(sale), 0)), profit: round(matches.reduce((sum, sale) => sum + saleTotal(sale) - saleCost(sale), 0)), orders: matches.length });
  }
  return result;
}

export function topProducts(sales: Sale[], products: Product[], period: Period, today = DEMO_TODAY) {
  const totals = new Map<string, { quantity: number; revenue: number; profit: number }>();
  filterSales(sales, period, today).filter(sale => sale.status === 'Completed').forEach(sale => {
    sale.items.forEach(item => {
      const current = totals.get(item.productId) || { quantity: 0, revenue: 0, profit: 0 };
      current.quantity += item.quantity;
      current.revenue += item.quantity * item.unitPrice;
      current.profit += item.quantity * (item.unitPrice - item.unitCost);
      totals.set(item.productId, current);
    });
  });
  return products.map(product => ({ ...product, quantity: 0, revenue: 0, profit: 0, ...totals.get(product.id) }))
    .sort((a, b) => b.revenue - a.revenue);
}

export function categoryBreakdown(sales: Sale[], products: Product[], period: Period, today = DEMO_TODAY) {
  const totals = new Map<string, number>();
  topProducts(sales, products, period, today).forEach(product => totals.set(product.category, (totals.get(product.category) || 0) + product.revenue));
  const total = [...totals.values()].reduce((sum, value) => sum + value, 0);
  return [...totals].map(([name, value]) => ({ name, value: round(value), percentage: total ? round(value / total * 100) : 0 })).sort((a, b) => b.value - a.value);
}

export function paymentBreakdown(sales: Sale[], period: Period, today = DEMO_TODAY) {
  const completed = filterSales(sales, period, today).filter(sale => sale.status === 'Completed');
  const total = completed.reduce((sum, sale) => sum + saleTotal(sale), 0);
  return (['UPI', 'Cash', 'Credit', 'Card'] as const).map(name => {
    const matches = completed.filter(sale => sale.payment === name);
    const value = round(matches.reduce((sum, sale) => sum + saleTotal(sale), 0));
    return { name, value, count: matches.length, percentage: total ? round(value / total * 100) : 0 };
  });
}

export function formatCurrency(value: number, compact = false) {
  return new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0, ...(compact ? { notation: 'compact' as const, maximumFractionDigits: 1 } : {}) }).format(value);
}
