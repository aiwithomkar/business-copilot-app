/** Fictional demonstration records. No customer, payment or supplier systems are connected. */
export type PaymentMethod = 'UPI' | 'Cash' | 'Credit' | 'Card';
export type SaleStatus = 'Completed' | 'Pending' | 'Cancelled';
export type Product = {
  id: string; name: string; category: string; sku: string; price: number; cost: number;
  stock: number; reorderPoint: number; unit: string; supplierId: string; expiryDate?: string;
};
export type SaleItem = { productId: string; quantity: number; unitPrice: number; unitCost: number };
export type Sale = {
  id: string; customerId: string; items: SaleItem[]; date: string;
  payment: PaymentMethod; status: SaleStatus;
};
export type Customer = {
  id: string; name: string; phone: string; creditBalance: number; creditLimit: number; lastVisit: string;
};
export type Supplier = {
  id: string; name: string; category: string; phone: string; outstanding: number; nextDelivery: string;
};
export type Expense = { id: string; name: string; category: string; amount: number; date: string };

export const seedProducts: Product[] = [
  { id: 'p1', name: 'Demo Item 1', category: 'Staples & grains', sku: 'ST-001', price: 285, cost: 235, stock: 42, reorderPoint: 12, unit: '5 kg', supplierId: 's1', expiryDate: '2027-03-12' },
  { id: 'p2', name: 'Demo Item 2', category: 'Dairy & eggs', sku: 'DA-002', price: 28, cost: 24, stock: 8, reorderPoint: 20, unit: '500 ml', supplierId: 's2', expiryDate: '2026-11-17' },
  { id: 'p3', name: 'Demo Item 3', category: 'Staples & grains', sku: 'ST-003', price: 185, cost: 145, stock: 36, reorderPoint: 10, unit: '1 kg', supplierId: 's1', expiryDate: '2027-06-01' },
  { id: 'p4', name: 'Demo Item 4', category: 'Cooking essentials', sku: 'CO-004', price: 165, cost: 132, stock: 6, reorderPoint: 12, unit: '1 L', supplierId: 's1', expiryDate: '2027-04-20' },
  { id: 'p5', name: 'Demo Item 5', category: 'Beverages', sku: 'BE-005', price: 145, cost: 112, stock: 54, reorderPoint: 15, unit: '250 g', supplierId: 's3', expiryDate: '2027-05-15' },
  { id: 'p6', name: 'Demo Item 6', category: 'Snacks & biscuits', sku: 'SN-006', price: 25, cost: 19, stock: 120, reorderPoint: 30, unit: '250 g', supplierId: 's3', expiryDate: '2027-01-10' },
  { id: 'p7', name: 'Demo Item 7', category: 'Home & personal care', sku: 'HO-007', price: 215, cost: 164, stock: 28, reorderPoint: 10, unit: '1 kg', supplierId: 's4' },
  { id: 'p8', name: 'Demo Item 8', category: 'Cooking essentials', sku: 'CO-008', price: 28, cost: 21, stock: 65, reorderPoint: 20, unit: '1 kg', supplierId: 's1', expiryDate: '2027-08-01' },
  { id: 'p9', name: 'Demo Item 9', category: 'Dairy & eggs', sku: 'DA-009', price: 55, cost: 40, stock: 4, reorderPoint: 10, unit: '6 pcs', supplierId: 's2', expiryDate: '2026-11-20' },
  { id: 'p10', name: 'Demo Item 10', category: 'Bakery', sku: 'BA-010', price: 50, cost: 37, stock: 0, reorderPoint: 8, unit: '400 g', supplierId: 's3', expiryDate: '2026-11-16' },
  { id: 'p11', name: 'Demo Item 11', category: 'Staples & grains', sku: 'ST-011', price: 155, cost: 118, stock: 32, reorderPoint: 12, unit: '1 kg', supplierId: 's1', expiryDate: '2027-02-15' },
  { id: 'p12', name: 'Demo Item 12', category: 'Home & personal care', sku: 'HO-012', price: 62, cost: 44, stock: 48, reorderPoint: 15, unit: '100 g', supplierId: 's4' },
];

export const seedCustomers: Customer[] = [
  { id: 'c1', name: 'Demo Customer 1', phone: '+1 202 555 0101', creditBalance: 1250, creditLimit: 5000, lastVisit: '2026-11-15' },
  { id: 'c2', name: 'Demo Customer 2', phone: '+1 202 555 0102', creditBalance: 2340, creditLimit: 4000, lastVisit: '2026-11-15' },
  { id: 'c3', name: 'Demo Customer 3', phone: '+1 202 555 0103', creditBalance: 0, creditLimit: 3000, lastVisit: '2026-11-14' },
  { id: 'c4', name: 'Demo Customer 4', phone: '+1 202 555 0104', creditBalance: 4200, creditLimit: 5000, lastVisit: '2026-11-15' },
  { id: 'c5', name: 'Demo Customer 5', phone: '+1 202 555 0105', creditBalance: 850, creditLimit: 3000, lastVisit: '2026-11-13' },
  { id: 'c6', name: 'Demo Customer 6', phone: '+1 202 555 0106', creditBalance: 0, creditLimit: 2000, lastVisit: '2026-11-15' },
  { id: 'c7', name: 'Demo Customer 7', phone: '+1 202 555 0107', creditBalance: 1780, creditLimit: 3000, lastVisit: '2026-11-14' },
  { id: 'c8', name: 'Demo Customer 8', phone: '+1 202 555 0108', creditBalance: 0, creditLimit: 4000, lastVisit: '2026-11-12' },
];

export const seedSuppliers: Supplier[] = [
  { id: 's1', name: 'Demo Supplier 1', category: 'Staples & essentials', phone: '+1 202 555 0101', outstanding: 12450, nextDelivery: '2026-11-16' },
  { id: 's2', name: 'Demo Supplier 2', category: 'Dairy & eggs', phone: '+1 202 555 0102', outstanding: 3250, nextDelivery: '2026-11-16' },
  { id: 's3', name: 'Demo Supplier 3', category: 'Snacks, bakery & beverages', phone: '+1 202 555 0103', outstanding: 6800, nextDelivery: '2026-11-18' },
  { id: 's4', name: 'Demo Supplier 4', category: 'Home & personal care', phone: '+1 202 555 0104', outstanding: 0, nextDelivery: '2026-11-20' },
];

// Deterministic dates and baskets make filters and charts reproducible. A small
// October baseline supports the month-to-date comparison. These are demo sales,
// not a historical reconstruction of the connected shop's activity.
function makeSales(): Sale[] {
  const sales: Sale[] = [];
  let sequence = 1000;
  for (const month of ['10', '11']) {
    for (let day = 1; day <= 15; day += 1) {
      const count = month === '11' ? (day === 15 ? 8 : 3 + day % 3) : 3;
      for (let basket = 0; basket < count; basket += 1) {
        const index = day * 7 + basket * 3 + (month === '11' ? 4 : 0);
        const ids = [...new Set([0, 2, (index + 3) % 12, (index + 5) % 12, (index + 8) % 12])];
        const items: SaleItem[] = ids.map((productIndex, itemIndex) => {
          const product = seedProducts[productIndex];
          return { productId: product.id, quantity: 1 + (day + basket + itemIndex) % 3, unitPrice: product.price, unitCost: product.cost };
        });
        const status: SaleStatus = month === '11' && day === 15 && basket === 7 ? 'Pending'
          : day % 7 === 0 && basket === 2 ? 'Cancelled' : 'Completed';
        const payment: PaymentMethod = ['UPI', 'Cash', 'UPI', 'Credit', 'Card'][index % 5] as PaymentMethod;
        sales.push({
          id: `KN-${++sequence}`, customerId: seedCustomers[index % seedCustomers.length].id,
          items, date: `2026-${month}-${String(day).padStart(2, '0')}T${String(9 + basket).padStart(2, '0')}:${String((day * 7 + basket * 11) % 60).padStart(2, '0')}:00+05:30`,
          payment, status,
        });
      }
    }
  }
  return sales.sort((a, b) => b.date.localeCompare(a.date));
}

export const seedSales = makeSales();
export const seedExpenses: Expense[] = [
  { id: 'e1', name: 'Store rent', category: 'Rent', amount: 6000, date: '2026-11-01' },
  { id: 'e2', name: 'Electricity bill', category: 'Utilities', amount: 1480, date: '2026-11-05' },
  { id: 'e3', name: 'Store assistant', category: 'Staff', amount: 4500, date: '2026-11-10' },
  { id: 'e4', name: 'Packaging supplies', category: 'Supplies', amount: 360, date: '2026-11-14' },
  { id: 'e5', name: 'Local transport', category: 'Transport', amount: 180, date: '2026-11-15' },
  { id: 'e6', name: 'Store rent', category: 'Rent', amount: 6000, date: '2026-10-01' },
  { id: 'e7', name: 'Electricity bill', category: 'Utilities', amount: 1320, date: '2026-10-05' },
  { id: 'e8', name: 'Store assistant', category: 'Staff', amount: 4500, date: '2026-10-10' },
];
