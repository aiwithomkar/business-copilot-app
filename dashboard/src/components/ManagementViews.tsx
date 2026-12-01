import { useEffect, useState } from 'react';
import { ArrowDownToLine, ArrowUpRight, ChevronLeft, ChevronRight, Package, Plus, Receipt, Search, SlidersHorizontal, Truck, Users } from 'lucide-react';
import type { Product, Sale } from '../data';
import { calculateMetrics, DEMO_TODAY, filterSales, formatCurrency as money, getPeriodBounds, paymentBreakdown, saleTotal, topProducts, type Period, type StoreData } from '../metrics';
import './management.css';

type Props = {
  view: string;
  data: StoreData;
  period: Period;
  query: string;
  inventoryFilter: string;
  setInventoryFilter: (value: string) => void;
  onAction: (action: string, payload?: unknown) => void;
  storeName: string;
  ownerName: string;
  target: number;
};

const dateLabel = (date: string) => !date ? 'Not scheduled' : new Date(`${date.slice(0, 10)}T12:00:00Z`).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
const match = (query: string, ...values: string[]) => values.join(' ').toLowerCase().includes(query.trim().toLowerCase());
const initials = (name: string) => name.split(' ').slice(0, 2).map(part => part[0]).join('');

function Summary({ items }: { items: { label: string; value: string | number; detail: string }[] }) {
  return <div className="mini-stats">{items.map(item => <div className="mini-stat" key={item.label}><span className="muted">{item.label}</span><strong>{item.value}</strong><small className="muted">{item.detail}</small></div>)}</div>;
}

function Empty({ children = 'Try a different search or filter.' }: { children?: React.ReactNode }) {
  return <div className="empty-state"><Search size={25} strokeWidth={1.5} /><h3>No matching records</h3><p>{children}</p></div>;
}

function Status({ status }: { status: string }) {
  return <span className={`badge ${status === 'Completed' || status === 'In stock' || status === 'Settled' ? 'success' : status === 'Cancelled' || status === 'Out of stock' ? 'danger' : 'warning'}`}><span className="status-dot" />{status}</span>;
}

function InventoryView({ data, query, inventoryFilter, setInventoryFilter, onAction }: Props) {
  const [category, setCategory] = useState('All categories');
  const [sort, setSort] = useState('name');
  const metrics = calculateMetrics(data, 'month');
  const expiryIds = new Set(metrics.expiringProducts.map(product => product.id));
  const categories = [...new Set(data.products.map(product => product.category))];
  const products = data.products.filter(product => match(query, product.name, product.sku, product.category))
    .filter(product => category === 'All categories' || product.category === category)
    .filter(product => inventoryFilter === 'low' ? product.stock <= product.reorderPoint : inventoryFilter === 'expiring' ? expiryIds.has(product.id) : inventoryFilter === 'out' ? product.stock === 0 : true)
    .sort((a, b) => sort === 'stock' ? a.stock - b.stock : sort === 'value' ? b.stock * b.cost - a.stock * a.cost : a.name.localeCompare(b.name));
  const productStatus = (product: Product) => product.stock === 0 ? 'Out of stock' : product.stock <= product.reorderPoint ? 'Low stock' : 'In stock';
  return <div className="management-view">
    <Summary items={[{ label: 'Inventory value', value: money(metrics.inventoryValue), detail: 'At purchase cost · current stock' }, { label: 'Products on shelf', value: metrics.productCount, detail: `${metrics.inventoryUnits} units in stock` }, { label: 'Low stock', value: metrics.lowStock, detail: 'At or below reorder level' }, { label: 'Expiring soon', value: metrics.expiringProducts.length, detail: 'In-stock products · next 7 days' }]} />
    <section className="panel"><div className="panel-head"><div><h2>Your inventory</h2><p className="muted">A clear view of everything on your shelves.</p></div><Package size={21} className="muted" /></div>
      <div className="toolbar management-toolbar"><div className="management-tabs" aria-label="Inventory filters">{[['all', 'All products'], ['low', `Low stock (${metrics.lowStock})`], ['expiring', 'Expiring soon'], ['out', 'Out of stock']].map(([key, label]) => <button key={key} className={inventoryFilter === key ? 'active' : ''} onClick={() => setInventoryFilter(key)} aria-pressed={inventoryFilter === key}>{label}</button>)}</div><div className="management-selects"><select aria-label="Product category" value={category} onChange={event => setCategory(event.target.value)}><option>All categories</option>{categories.map(value => <option key={value}>{value}</option>)}</select><select aria-label="Sort products" value={sort} onChange={event => setSort(event.target.value)}><option value="name">Name A–Z</option><option value="stock">Stock: low to high</option><option value="value">Highest stock value</option></select></div></div>
      {products.length ? <div className="table-wrap"><table className="data-table"><thead><tr><th>Product</th><th>Category</th><th>Price / margin</th><th>Stock</th><th>Stock value</th><th>Expiry</th><th>Status</th><th><span className="sr-only">Actions</span></th></tr></thead><tbody>{products.map(product => <tr key={product.id}><td><div className="product-cell"><span className="product-symbol"><Package size={17} /></span><span><strong>{product.name}</strong><small className="muted">{product.sku} · {product.unit}</small></span></div></td><td>{product.category}</td><td><strong>{money(product.price)}</strong><small className="muted">{Math.round((product.price - product.cost) / product.price * 100)}% margin</small></td><td><strong>{product.stock}</strong><small className="muted">Reorder at {product.reorderPoint}</small></td><td>{money(product.stock * product.cost)}</td><td>{product.expiryDate ? dateLabel(product.expiryDate) : '—'}</td><td><Status status={productStatus(product)} /></td><td><button className="button button-small" onClick={() => onAction('restock', product)}>Restock</button></td></tr>)}</tbody></table></div> : <Empty />}
      <div className="management-footnote">{products.length} of {data.products.length} products · Stock value uses purchase cost.</div>
    </section>
  </div>;
}

function SalesView({ data, period, query, onAction }: Props) {
  const [status, setStatus] = useState('All orders');
  const [page, setPage] = useState(1);
  const metrics = calculateMetrics(data, period);
  const customerName = (sale: Sale) => data.customers.find(customer => customer.id === sale.customerId)?.name || 'Walk-in customer';
  const sales = filterSales(data.sales, period).filter(sale => status === 'All orders' || sale.status === status).filter(sale => match(query, sale.id, customerName(sale), sale.payment, sale.status)).sort((a, b) => b.date.localeCompare(a.date));
  useEffect(() => setPage(1), [query, period, status]);
  const lastPage = Math.max(1, Math.ceil(sales.length / 10));
  const safePage = Math.min(page, lastPage);
  return <div className="management-view">
    <Summary items={[{ label: 'Total sales', value: money(metrics.revenue), detail: `${metrics.completedOrders} completed orders` }, { label: 'Average basket', value: money(metrics.averageBasket), detail: `${metrics.unitsSold} units sold` }, { label: 'Pending orders', value: metrics.pendingOrders, detail: 'Not included in revenue' }, { label: 'Collected sales', value: money(metrics.collectedRevenue), detail: `${money(metrics.creditSales)} sold on credit` }]} />
    <section className="panel"><div className="panel-head"><div><h2>Sales & orders</h2><p className="muted">Every basket, every payment, all in one place.</p></div><button className="button button-small" onClick={() => onAction('export')}><ArrowDownToLine size={15} />Export</button></div>
      <div className="toolbar management-toolbar"><div className="management-tabs" aria-label="Order status">{['All orders', 'Completed', 'Pending', 'Cancelled'].map(value => <button key={value} className={status === value ? 'active' : ''} onClick={() => setStatus(value)} aria-pressed={status === value}>{value}</button>)}</div><span className="muted">{sales.length} orders</span></div>
      {sales.length ? <div className="table-wrap"><table className="data-table"><thead><tr><th>Order</th><th>Customer</th><th>Items</th><th>Amount</th><th>Payment</th><th>Status</th><th><span className="sr-only">Actions</span></th></tr></thead><tbody>{sales.slice((safePage - 1) * 10, safePage * 10).map(sale => <tr key={sale.id}><td><button className="management-text-button" onClick={() => onAction('sale-detail', sale)}>#{sale.id}</button><small className="muted">{dateLabel(sale.date)} · {sale.date.slice(11, 16)}</small></td><td>{customerName(sale)}</td><td>{sale.items.reduce((sum, item) => sum + item.quantity, 0)} items</td><td><strong>{money(saleTotal(sale))}</strong></td><td>{sale.payment}</td><td><Status status={sale.status} /></td><td>{sale.status === 'Pending' ? <button className="button button-small" onClick={() => onAction('cancel-sale', sale)}>Cancel</button> : <button className="management-icon-button" aria-label={`View order ${sale.id}`} onClick={() => onAction('sale-detail', sale)}><ArrowUpRight size={17} /></button>}</td></tr>)}</tbody></table></div> : <Empty />}
      <div className="management-pagination"><span className="muted">{sales.length ? `${(safePage - 1) * 10 + 1}–${Math.min(safePage * 10, sales.length)} of ${sales.length} orders` : '0 orders'}</span><div><button className="button button-small" aria-label="Previous page" disabled={safePage === 1} onClick={() => setPage(safePage - 1)}><ChevronLeft size={16} /></button><span>Page {safePage} of {lastPage}</span><button className="button button-small" aria-label="Next page" disabled={safePage === lastPage} onClick={() => setPage(safePage + 1)}><ChevronRight size={16} /></button></div></div>
    </section>
  </div>;
}

function CustomersView({ data, period, query, onAction }: Props) {
  const [creditOnly, setCreditOnly] = useState(false);
  const metrics = calculateMetrics(data, period);
  const sales = filterSales(data.sales, period).filter(sale => sale.status === 'Completed');
  const customers = data.customers.filter(customer => match(query, customer.name, customer.phone)).filter(customer => !creditOnly || customer.creditBalance > 0);
  return <div className="management-view">
    <Summary items={[{ label: 'Your customers', value: metrics.customerCount, detail: `${metrics.activeCustomers} shopped in this period` }, { label: 'Returning customers', value: `${metrics.repeatCustomerRate}%`, detail: '2+ purchases within selected period' }, { label: 'Customer credit', value: money(metrics.creditOutstanding), detail: 'Current outstanding balance' }, { label: 'Open balances', value: metrics.creditCustomers, detail: 'Customers with an amount due' }]} />
    <section className="panel"><div className="panel-head"><div><h2>People behind the purchases</h2><p className="muted">Know your regulars. Keep the khata simple.</p></div><Users size={21} className="muted" /></div><div className="toolbar management-toolbar"><div className="management-tabs"><button className={!creditOnly ? 'active' : ''} onClick={() => setCreditOnly(false)} aria-pressed={!creditOnly}>All customers</button><button className={creditOnly ? 'active' : ''} onClick={() => setCreditOnly(true)} aria-pressed={creditOnly}>Open credit balances</button></div><span className="muted">{customers.length} customers</span></div>
      {customers.length ? <div className="table-wrap"><table className="data-table"><thead><tr><th>Customer</th><th>Orders this period</th><th>Spend this period</th><th>Credit balance</th><th>Last visit</th><th><span className="sr-only">Actions</span></th></tr></thead><tbody>{customers.map(customer => { const customerSales = sales.filter(sale => sale.customerId === customer.id); return <tr key={customer.id}><td><div className="product-cell"><span className="management-avatar">{initials(customer.name)}</span><span><strong>{customer.name}</strong><small className="muted">{customer.phone}</small></span></div></td><td>{customerSales.length}</td><td>{money(customerSales.reduce((sum, sale) => sum + saleTotal(sale), 0))}</td><td>{customer.creditBalance ? <><strong>{money(customer.creditBalance)}</strong><small className="muted">of {money(customer.creditLimit)} limit</small></> : <Status status="Settled" />}</td><td>{dateLabel(customer.lastVisit)}</td><td>{customer.creditBalance > 0 && <button className="button button-small" onClick={() => onAction('payment', customer)}>Record payment</button>}</td></tr>; })}</tbody></table></div> : <Empty />}
      <div className="management-footnote">Credit balances are current snapshots. Recording a payment updates this demo ledger.</div>
    </section>
  </div>;
}

function SuppliersView({ data, query, onAction }: Props) {
  const metrics = calculateMetrics(data, 'month');
  const suppliers = data.suppliers.filter(supplier => match(query, supplier.name, supplier.category, supplier.phone));
  return <div className="management-view">
    <Summary items={[{ label: 'Supplier partners', value: data.suppliers.length, detail: 'Saved in your store directory' }, { label: 'Supplier payables', value: money(metrics.supplierPayables), detail: 'Current outstanding balance' }, { label: 'Arriving tomorrow', value: data.suppliers.filter(supplier => supplier.nextDelivery === '2026-11-16').length, detail: 'Scheduled supplier deliveries' }, { label: 'Products to reorder', value: metrics.lowStock, detail: 'At or below reorder level' }]} />
    <section className="panel"><div className="panel-head"><div><h2>A well-stocked partnership</h2><p className="muted">Your suppliers, upcoming deliveries and amounts due.</p></div><Truck size={21} className="muted" /></div>
      {suppliers.length ? <div className="table-wrap"><table className="data-table"><thead><tr><th>Supplier</th><th>Supplies</th><th>Products</th><th>Outstanding</th><th>Next delivery</th><th><span className="sr-only">Actions</span></th></tr></thead><tbody>{suppliers.map(supplier => <tr key={supplier.id}><td><button className="management-text-button" onClick={() => onAction('supplier-detail', supplier)}>{supplier.name}</button><small className="muted">{supplier.phone}</small></td><td>{supplier.category}</td><td>{data.products.filter(product => product.supplierId === supplier.id).length} products</td><td>{supplier.outstanding ? <strong>{money(supplier.outstanding)}</strong> : <Status status="Settled" />}</td><td>{dateLabel(supplier.nextDelivery)}</td><td><button className="button button-small" onClick={() => onAction('purchase-order', supplier)}><Plus size={14} />Purchase draft</button></td></tr>)}</tbody></table></div> : <Empty />}
      <div className="management-footnote">Purchase drafts stay in this demo. They are not sent to suppliers.</div>
    </section>
  </div>;
}

function ExpensesView({ data, period, query, onAction }: Props) {
  const bounds = getPeriodBounds(period);
  const metrics = calculateMetrics(data, period);
  const expenses = data.expenses.filter(expense => expense.date >= bounds.start && expense.date <= bounds.end).filter(expense => match(query, expense.name, expense.category)).sort((a, b) => b.date.localeCompare(a.date));
  const topCategory = Object.entries(data.expenses.filter(expense => expense.date >= bounds.start && expense.date <= bounds.end).reduce<Record<string, number>>((totals, expense) => ({ ...totals, [expense.category]: (totals[expense.category] || 0) + expense.amount }), {})).sort((a, b) => b[1] - a[1])[0];
  return <div className="management-view">
    <Summary items={[{ label: 'Operating expenses', value: money(metrics.expenses), detail: 'Recorded in selected period' }, { label: 'Gross profit', value: money(metrics.grossProfit), detail: 'Revenue less cost of goods' }, { label: 'Net profit', value: money(metrics.netProfit), detail: 'Gross profit less operating expenses' }, { label: 'Largest expense category', value: topCategory?.[0] || '—', detail: topCategory ? money(topCategory[1]) : 'No expenses in this period' }]} />
    <section className="panel"><div className="panel-head"><div><h2>Every rupee, accounted for</h2><p className="muted">The everyday costs of running your store.</p></div><button className="button button-primary button-small" onClick={() => onAction('expense')}><Plus size={16} />Add expense</button></div>
      {expenses.length ? <div className="table-wrap"><table className="data-table"><thead><tr><th>Expense</th><th>Category</th><th>Date</th><th>Amount</th></tr></thead><tbody>{expenses.map(expense => <tr key={expense.id}><td><div className="product-cell"><span className="product-symbol"><Receipt size={17} /></span><strong>{expense.name}</strong></div></td><td><span className="badge neutral">{expense.category}</span></td><td>{dateLabel(expense.date)}</td><td><strong>{money(expense.amount)}</strong></td></tr>)}</tbody><tfoot><tr><td colSpan={3}>Total shown</td><td>{money(expenses.reduce((sum, expense) => sum + expense.amount, 0))}</td></tr></tfoot></table></div> : <Empty>No expenses match this period or search. Add an expense to start a record.</Empty>}
    </section>
  </div>;
}

function ReportsView({ data, period, query, onAction }: Props) {
  const metrics = calculateMetrics(data, period);
  const products = topProducts(data.sales, data.products, period).filter(product => match(query, product.name, product.category)).filter(product => product.quantity > 0);
  const payments = paymentBreakdown(data.sales, period);
  return <div className="management-view">
    <Summary items={[{ label: 'Gross margin', value: `${metrics.grossMargin}%`, detail: 'Gross profit as a share of revenue' }, { label: 'Net profit', value: money(metrics.netProfit), detail: 'After cost of goods and expenses' }, { label: 'Units sold', value: metrics.unitsSold, detail: `${metrics.completedOrders} completed orders` }, { label: 'Average basket', value: money(metrics.averageBasket), detail: 'Revenue per completed order' }]} />
    <div className="management-report-grid"><section className="panel"><div className="panel-head"><div><h2>Profit & loss</h2><p className="muted">The story behind your sales.</p></div><button className="button button-small" onClick={() => onAction('export')}><ArrowDownToLine size={15} />Export</button></div><dl className="management-ledger"><div><dt>Sales revenue</dt><dd>{money(metrics.revenue)}</dd></div><div><dt>Cost of goods sold</dt><dd>−{money(metrics.cogs)}</dd></div><div className="subtotal"><dt>Gross profit</dt><dd>{money(metrics.grossProfit)}</dd></div><div><dt>Operating expenses</dt><dd>−{money(metrics.expenses)}</dd></div><div className="total"><dt>Net profit</dt><dd>{money(metrics.netProfit)}</dd></div></dl><div className="management-footnote">Completed sales, including credit. Tax and owner withdrawals are not modeled.</div></section>
      <section className="panel"><div className="panel-head"><div><h2>How customers pay</h2><p className="muted">Payment mix across completed sales.</p></div></div><div className="management-payment-bars">{payments.map(payment => <div key={payment.name}><div><strong>{payment.name}</strong><span>{money(payment.value)} <small className="muted">· {payment.percentage}%</small></span></div><div className="management-bar-track"><span style={{ width: `${payment.percentage}%` }} /></div><small className="muted">{payment.count} orders</small></div>)}</div></section></div>
    <section className="panel"><div className="panel-head"><div><h2>Your best sellers</h2><p className="muted">Products ranked by revenue in this period.</p></div><span className="badge neutral">{products.length} products</span></div>{products.length ? <div className="table-wrap"><table className="data-table"><thead><tr><th>Rank</th><th>Product</th><th>Units sold</th><th>Revenue</th><th>Gross profit</th><th>Margin</th></tr></thead><tbody>{products.map((product, index) => <tr key={product.id}><td><span className="management-rank">{String(index + 1).padStart(2, '0')}</span></td><td><strong>{product.name}</strong><small className="muted">{product.category} · {product.unit}</small></td><td>{product.quantity}</td><td><strong>{money(product.revenue)}</strong></td><td>{money(product.profit)}</td><td>{product.revenue ? (product.profit / product.revenue * 100).toFixed(1) : '0'}%</td></tr>)}</tbody></table></div> : <Empty />}</section>
  </div>;
}

function SettingsView({ storeName, ownerName, target, onAction }: Props) {
  const [name, setName] = useState(storeName);
  const [owner, setOwner] = useState(ownerName);
  const [dailyTarget, setDailyTarget] = useState(String(target));

  useEffect(() => { setName(storeName); setOwner(ownerName); setDailyTarget(String(target)); }, [storeName, ownerName, target]);
  return <div className="management-view management-settings"><section className="panel"><div className="panel-head"><div><h2>Make yourself at home</h2><p className="muted">A few details that make this workspace yours.</p></div><SlidersHorizontal size={20} className="muted" /></div><form className="management-settings-form" onSubmit={event => { event.preventDefault(); onAction('save-settings', { storeName: name.trim(), ownerName: owner.trim(), target: Number(dailyTarget) }); }}><div className="form-grid"><label className="field">Your name <span className="muted">For spoken greetings</span><input maxLength={80} value={owner} onChange={event => { setOwner(event.target.value); }} placeholder="Your name" /></label><label className="field">Store name<input required minLength={2} maxLength={60} value={name} onChange={event => { setName(event.target.value); }} /></label><label className="field">Daily sales target (₹)<input required type="number" min="1" max="10000000" step="1" value={dailyTarget} onChange={event => { setDailyTarget(event.target.value); }} /></label></div><div className="management-settings-detail"><span>Currency<strong>Indian rupee (INR)</strong></span><span>Store timezone<strong>Asia/Kolkata</strong></span><span>Demo reference date<strong>{dateLabel(DEMO_TODAY)}</strong></span></div><div className="management-form-actions"><button className="button button-primary" type="submit" disabled={!name.trim() || !Number.isFinite(Number(dailyTarget)) || Number(dailyTarget) <= 0}>Save changes</button></div></form></section>
    <section className="panel"><div className="panel-head"><div><h2>Your demo workspace</h2><p className="muted">Explore the complete store experience with sample records.</p></div></div><div className="management-settings-form"><p className="muted">Sample sales, stock and balance changes are saved in this browser. They do not move money. Supplier calling is separate and can place real calls when live calling is enabled.</p><div className="management-reset-row"><div><strong>Start fresh</strong><p className="muted">Restore the original sample records and workspace settings.</p></div><button className="button" onClick={() => onAction('reset')}>Reset demo data</button></div></div></section></div>;

}

export function ManagementViews(props: Props) {
  if (props.view === 'inventory') return <InventoryView {...props} />;
  if (props.view === 'sales') return <SalesView {...props} />;
  if (props.view === 'customers') return <CustomersView {...props} />;
  if (props.view === 'suppliers') return <SuppliersView {...props} />;
  if (props.view === 'expenses') return <ExpensesView {...props} />;
  if (props.view === 'reports') return <ReportsView {...props} />;
  if (props.view === 'settings') return <SettingsView {...props} />;
  return null;
}
