import { useEffect, useId, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { Plus, Trash2, X } from 'lucide-react';
import type { Customer, PaymentMethod, Product, Sale, Supplier } from '../data';
import { DEMO_TODAY, formatCurrency, saleTotal } from '../metrics';
import type { StoreData } from '../metrics';

export type DashboardDialog = { type: string; payload?: unknown };
type Props = { dialog: DashboardDialog | null; data: StoreData; onClose: () => void; saving?: boolean; onCommit: (type: string, payload: unknown) => void };
type BasketLine = { key: number; productId: string; quantity: string };

const titles: Record<string, string> = {
  'new-sale': 'A new sale', restock: 'Receive stock', payment: 'Record a credit payment', expense: 'Add an expense',
  'sale-detail': 'Sale details', 'supplier-detail': 'Supplier details', 'purchase-order': 'Create a purchase draft', reset: 'Reset demo workspace?',
};

export default function Dialogs(props: Props) {
  if (!props.dialog) return null;
  return <DialogContent key={`${props.dialog.type}-${(props.dialog.payload as {id?: string})?.id || ''}`} {...props} dialog={props.dialog} />;
}

function DialogContent({ dialog, data, onClose, onCommit, saving }: Props & { dialog: DashboardDialog }) {
  const headingId = useId();
  const panel = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const [error, setError] = useState('');
  const [customerId, setCustomerId] = useState(data.customers[0]?.id || '');
  const [payment, setPayment] = useState<PaymentMethod>('UPI');
  const firstProduct = data.products.find(product => product.stock > 0);
  const [lines, setLines] = useState<BasketLine[]>([{ key: 0, productId: firstProduct?.id || '', quantity: '1' }]);
  const nextLine = useRef(1);
  const [quantity, setQuantity] = useState('12');
  const [amount, setAmount] = useState('');
  const [name, setName] = useState('');
  const [category, setCategory] = useState('Supplies');
  const [date, setDate] = useState(DEMO_TODAY);
  const supplier = dialog.payload as Supplier | undefined;
  const suppliedProducts = data.products.filter(product => product.supplierId === supplier?.id);
  const [productId, setProductId] = useState(suppliedProducts[0]?.id || '');
  const product = dialog.payload as Product | undefined;
  const customer = dialog.payload as Customer | undefined;
  const sale = dialog.payload as Sale | undefined;

  useEffect(() => {
    const previouslyFocused = document.activeElement as HTMLElement | null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const element = panel.current;
    const selector = 'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]';
    const firstField = element?.querySelector<HTMLElement>('input, select');
    (firstField || element?.querySelector<HTMLElement>('button') || element)?.focus();
    function handleKey(event: KeyboardEvent) {
      if (event.key === 'Escape') { event.preventDefault(); closeRef.current(); return; }
      if (event.key !== 'Tab' || !element) return;
      const focusable = [...element.querySelectorAll<HTMLElement>(selector)].filter(node => node.offsetParent !== null);
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (!first) { event.preventDefault(); element.focus(); return; }
      if (event.shiftKey && (document.activeElement === first || document.activeElement === element)) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
    document.addEventListener('keydown', handleKey);
    return () => { document.body.style.overflow = previousOverflow; document.removeEventListener('keydown', handleKey); previouslyFocused?.focus(); };
  }, []);

  const basketTotal = lines.reduce((sum, line) => sum + (data.products.find(item => item.id === line.productId)?.price || 0) * (Number(line.quantity) || 0), 0);
  function updateLine(key: number, changes: Partial<BasketLine>) { setLines(current => current.map(line => line.key === key ? { ...line, ...changes } : line)); setError(''); }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError('');
    const fail = (message: string) => setError(message);
    if (dialog.type === 'new-sale') {
      const selectedCustomer = data.customers.find(item => item.id === customerId);
      if (!selectedCustomer) return fail('Choose a customer for this sale.');
      if (!lines.length) return fail('Add at least one product.');
      const totals = new Map<string, number>();
      for (const line of lines) {
        const count = Number(line.quantity);
        if (!Number.isSafeInteger(count) || count <= 0) return fail('Enter a whole quantity greater than zero for every product.');
        if (!data.products.some(item => item.id === line.productId)) return fail('Choose a product for every line.');
        totals.set(line.productId, (totals.get(line.productId) || 0) + count);
      }
      for (const [id, count] of totals) {
        const selectedProduct = data.products.find(item => item.id === id)!;
        if (count > selectedProduct.stock) return fail(`${selectedProduct.name} has only ${selectedProduct.stock} units in stock.`);
      }
      if (payment === 'Credit' && selectedCustomer.creditBalance + basketTotal > selectedCustomer.creditLimit) return fail(`This sale exceeds ${selectedCustomer.name}’s credit limit. Available credit: ${formatCurrency(Math.max(0, selectedCustomer.creditLimit - selectedCustomer.creditBalance))}.`);
      onCommit('new-sale', { customerId, payment, items: [...totals].map(([id, count]) => ({ productId: id, quantity: count })) });
    } else if (dialog.type === 'restock') {
      const count = Number(quantity);
      if (!product || !Number.isSafeInteger(count) || count < 1 || count > 100000) return fail('Enter a whole quantity between 1 and 100,000.');
      onCommit('restock', { productId: product.id, quantity: count });
    } else if (dialog.type === 'payment') {
      const value = Number(amount);
      if (!customer || !Number.isFinite(value) || value <= 0 || value > customer.creditBalance) return fail('Enter an amount greater than zero and no more than the outstanding balance.');
      onCommit('payment', { customerId: customer.id, amount: Math.round(value * 100) / 100 });
    } else if (dialog.type === 'expense') {
      const value = Number(amount);
      if (!name.trim() || !Number.isFinite(value) || value <= 0) return fail('Add a description and an amount greater than zero.');
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || date > DEMO_TODAY) return fail('Choose a date on or before the demo date, 15 November 2026.');
      onCommit('expense', { name: name.trim(), category, amount: Math.round(value * 100) / 100, date });
    } else if (dialog.type === 'purchase-order') {
      const count = Number(quantity);
      if (!supplier || !suppliedProducts.some(item => item.id === productId)) return fail('Choose a product supplied by this supplier.');
      if (!Number.isSafeInteger(count) || count < 1 || count > 100000) return fail('Enter a whole quantity between 1 and 100,000.');
      onCommit('purchase-order', { supplierId: supplier.id, productId, quantity: count });
    } else if (dialog.type === 'reset') onCommit('reset', null);
  }

  let content: ReactNode;
  let submitLabel = '';
  if (dialog.type === 'new-sale') {
    submitLabel = 'Complete sale';
    content = <>
      <p className="muted">Record a sale and keep your stock and customer ledger in sync.</p>
      <div className="form-grid"><label className="field">Customer<select value={customerId} onChange={event => {setCustomerId(event.target.value);setError('');}} required>{data.customers.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><label className="field">Payment method<select value={payment} onChange={event => {setPayment(event.target.value as PaymentMethod);setError('');}}>{['UPI', 'Cash', 'Card', 'Credit'].map(method => <option key={method}>{method}</option>)}</select></label></div>
      <div className="sale-lines">{lines.map((line, index) => <div className="sale-line" key={line.key}><label className="field">Product {index + 1}<select aria-label={`Product ${index + 1}`} value={line.productId} onChange={event => updateLine(line.key, {productId: event.target.value})} required>{data.products.map(item => <option value={item.id} key={item.id} disabled={item.stock === 0}>{item.name} · {formatCurrency(item.price)}{item.stock === 0 ? ' · out of stock' : ''}</option>)}</select></label><label className="field">Quantity<input aria-label={`Quantity ${index + 1}`} type="number" min="1" step="1" value={line.quantity} onChange={event => updateLine(line.key, {quantity: event.target.value})} required /></label><button className="icon-button" type="button" aria-label={`Remove product ${index + 1}`} disabled={lines.length === 1} onClick={() => setLines(current => current.filter(item => item.key !== line.key))}><Trash2 size={17}/></button></div>)}</div>
      <button className="button button-small" type="button" onClick={() => setLines(current => [...current, {key: nextLine.current++, productId: firstProduct?.id || '', quantity: '1'}])}><Plus size={15}/> Add a product</button>
      <div className="total-row"><span>Total amount</span><strong>{formatCurrency(basketTotal)}</strong></div>
      {payment === 'Credit' && <p className="notice">This amount is added to the customer’s outstanding balance. No payment is processed.</p>}
    </>;
  } else if (dialog.type === 'restock' && product) {
    submitLabel = 'Receive stock';
    content = <><p className="muted">{product.name} · {product.unit}</p><div className="total-row"><span>Currently on the shelf</span><strong>{product.stock} units</strong></div><label className="field">Quantity received<input type="number" min="1" max="100000" step="1" value={quantity} onChange={event => setQuantity(event.target.value)} required /></label><div className="total-row"><span>New stock level</span><strong>{product.stock + (Number(quantity) || 0)} units</strong></div><p className="notice">Records stock already received in this demo workspace. It does not place an order or contact a supplier.</p></>;
  } else if (dialog.type === 'payment' && customer) {
    submitLabel = 'Record payment';
    content = <><p className="muted">{customer.name}</p><div className="total-row"><span>Outstanding balance</span><strong>{formatCurrency(customer.creditBalance)}</strong></div><label className="field">Amount received (₹)<input type="number" min="0.01" step="0.01" max={customer.creditBalance} placeholder="0.00" value={amount} onChange={event => setAmount(event.target.value)} required /></label><p className="notice">Record a payment you have already received. This updates the demo ledger; it does not charge the customer.</p></>;
  } else if (dialog.type === 'expense') {
    submitLabel = 'Save expense';
    content = <><label className="field">Description<input value={name} onChange={event => setName(event.target.value)} maxLength={100} placeholder="e.g. Packaging supplies" required /></label><div className="form-grid"><label className="field">Category<select value={category} onChange={event => setCategory(event.target.value)}>{['Rent', 'Utilities', 'Staff', 'Supplies', 'Transport', 'Maintenance', 'Other'].map(item => <option key={item}>{item}</option>)}</select></label><label className="field">Amount (₹)<input type="number" min="0.01" step="0.01" value={amount} placeholder="0.00" onChange={event => setAmount(event.target.value)} required /></label></div><label className="field">Date<input type="date" value={date} max={DEMO_TODAY} onChange={event => setDate(event.target.value)} required /></label><p className="notice">Expenses are included in net profit for the selected period.</p></>;
  } else if (dialog.type === 'sale-detail' && sale) {
    content = <><div className="total-row"><strong>#{sale.id}</strong><span className={`badge ${sale.status === 'Completed' ? 'success' : sale.status === 'Pending' ? 'warning' : 'neutral'}`}>{sale.status}</span></div><p className="muted">{data.customers.find(item => item.id === sale.customerId)?.name || 'Walk-in customer'} · {new Date(sale.date).toLocaleString('en-IN', {timeZone:'Asia/Kolkata', dateStyle:'medium', timeStyle:'short'})}</p><div className="table-wrap"><table className="data-table"><thead><tr><th>Product</th><th>Qty</th><th>Price</th><th>Total</th></tr></thead><tbody>{sale.items.map((item, index) => <tr key={`${item.productId}-${index}`}><td>{data.products.find(p => p.id === item.productId)?.name || item.productId}</td><td>{item.quantity}</td><td>{formatCurrency(item.unitPrice)}</td><td>{formatCurrency(item.unitPrice * item.quantity)}</td></tr>)}</tbody></table></div><div className="total-row"><span>Total · {sale.payment}</span><strong>{formatCurrency(saleTotal(sale))}</strong></div>{sale.status !== 'Completed' && <p className="notice">This {sale.status.toLowerCase()} sale is excluded from recognized revenue and profit.</p>}</>;
  } else if (dialog.type === 'supplier-detail' && supplier) {
    content = <><h3>{supplier.name}</h3><p className="muted">{supplier.category} · {supplier.phone}</p><div className="total-row"><span>Outstanding payable</span><strong>{formatCurrency(supplier.outstanding)}</strong></div><div className="total-row"><span>Next delivery</span><strong>{supplier.nextDelivery ? new Date(`${supplier.nextDelivery}T12:00:00`).toLocaleDateString('en-IN', {dateStyle:'medium'}) : 'Not scheduled'}</strong></div><h4>Supplied products</h4><div className="table-wrap"><table className="data-table"><thead><tr><th>Product</th><th>Unit cost</th><th>In stock</th></tr></thead><tbody>{suppliedProducts.map(item => <tr key={item.id}><td>{item.name}</td><td>{formatCurrency(item.cost)}</td><td>{item.stock}</td></tr>)}</tbody></table></div><p className="notice">Supplier details are fictional demo records.</p></>;
  } else if (dialog.type === 'purchase-order' && supplier) {
    submitLabel = 'Save purchase draft';
    content = <><p className="muted">For {supplier.name}</p><label className="field">Product<select value={productId} onChange={event => setProductId(event.target.value)} required>{suppliedProducts.map(item => <option key={item.id} value={item.id}>{item.name} · {item.unit}</option>)}</select></label><label className="field">Quantity<input type="number" min="1" max="100000" step="1" value={quantity} onChange={event => setQuantity(event.target.value)} required /></label><div className="total-row"><span>Estimated cost</span><strong>{formatCurrency((suppliedProducts.find(item => item.id === productId)?.cost || 0) * (Number(quantity) || 0))}</strong></div><p className="notice">A local purchase draft only. No supplier is contacted, stock is not changed, and no payment is made.</p></>;
  } else if (dialog.type === 'reset') {
    submitLabel = 'Reset demo data';
    content = <><p>Your locally saved sales, stock changes, credit payments, expenses, purchase drafts and store settings will return to the original demo.</p><p className="muted">This affects only this browser’s demo workspace.</p></>;
  } else content = <p className="muted">This record is no longer available.</p>;

  return <div className="modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}><div className="modal" ref={panel} role="dialog" aria-modal="true" aria-labelledby={headingId} tabIndex={-1}><div className="modal-head"><h2 id={headingId}>{titles[dialog.type] || 'Details'}</h2><button type="button" className="icon-button" aria-label="Close dialog" onClick={onClose}><X size={20}/></button></div><form onSubmit={submit}><div className="modal-body">{content}{error && <p className="error-message" role="alert">{error}</p>}</div><div className="modal-footer"><button type="button" className="button" onClick={onClose}>{submitLabel ? 'Cancel' : 'Done'}</button>{submitLabel && <button type="submit" className="button button-primary" disabled={saving}>{saving ? 'Saving…' : submitLabel}</button>}</div></form></div></div>;
}
