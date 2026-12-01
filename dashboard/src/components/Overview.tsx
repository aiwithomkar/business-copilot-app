import { useState } from 'react';
import { ArrowDownRight, ArrowUpRight, ArrowRight, Package, CalendarDays, Truck, ChevronRight } from 'lucide-react';
import { calculateMetrics, dailyRevenue, categoryBreakdown, filterSales, saleTotal, formatCurrency, getPeriodBounds } from '../metrics';
import type { Period, StoreData } from '../metrics';
import type { Sale } from '../data';

const colors = ['#8b5637','#b9805c','#d1a17e','#e8c8ad','#efdbc9','#c2ac98','#9d8d80'];
export function Status({status}:{status:string}) {return <span className={`badge ${status==='Completed'?'success':status==='Cancelled'?'neutral':'warning'}`}><span className="status-dot"/>{status}</span>}
function Change({value}:{value:number|null}) {return <span className={`change ${value!==null&&value<0?'negative':''}`}>{value===null?'No prior sales':<>{value<0?<ArrowDownRight size={13}/>:<ArrowUpRight size={13}/>} {Math.abs(value).toFixed(1)}%</>}</span>}

export default function Overview({data,period,target,onNavigate,onSale}:{data:StoreData;period:Period;target:number;onNavigate:(page:string,filter?:string)=>void;onSale:(sale:Sale)=>void}) {
 const [chartMode,setChartMode]=useState<'revenue'|'profit'>('revenue');
 const [hover,setHover]=useState<number|null>(null);
 const m=calculateMetrics(data,period), today=calculateMetrics(data,'today');
 const points=dailyRevenue(data.sales,period), previousDate=getPeriodBounds(period,undefined,true).end;
 const prev=dailyRevenue(data.sales,period,previousDate);
 const categories=categoryBreakdown(data.sales,data.products,period);
 const max=Math.max(...points.map(p=>p[chartMode]),...prev.map(p=>p[chartMode]),100);
 const ceiling=Math.ceil(max/1000)*1000;
 const px=(i:number)=>55+i*(650/(points.length-1||1));
 const py=(v:number)=>205-v/ceiling*174;
 const line=points.map((p,i)=>`${i?'L':'M'}${px(i)},${py(p[chartMode])}`).join(' ');
 const previousLine=prev.map((p,i)=>`${i?'L':'M'}${px(i)},${py(p[chartMode])}`).join(' ');
 const recent=filterSales(data.sales,period).slice().sort((a,b)=>b.date.localeCompare(a.date)).slice(0,5);
 let running=0;
 const segments=categories.map((c,i)=>{const start=running;running+=c.percentage;return `${colors[i%colors.length]} ${start}% ${running}%`});
 return <>
  <section className="stats-band" aria-label="Store metrics">
   <div className="stat"><span>Total sales</span><strong>{formatCurrency(m.revenue)}</strong><div><Change value={m.revenueChange}/><small>vs. previous period</small></div></div>
   <div className="stat"><span>Gross profit</span><strong>{formatCurrency(m.grossProfit)}</strong><div><Change value={m.grossProfitChange}/><small>{m.grossMargin}% margin</small></div></div>
   <div className="stat"><span>Completed orders</span><strong>{m.completedOrders}</strong><div><Change value={m.ordersChange}/><small>vs. previous period</small></div></div>
   <div className="stat"><span>Customer credit</span><strong>{formatCurrency(m.creditOutstanding)}</strong><div><span className="credit-note">{m.creditCustomers} open balances</span><button className="icon-button small" aria-label="View customer credit" onClick={()=>onNavigate('customers')}><ArrowUpRight size={16}/></button></div></div>
  </section>
  <div className="overview-grid">
   <section className="panel revenue-panel">
    <div className="panel-head"><div><h2>Revenue overview</h2><p className="panel-description">Your store’s performance, at a glance.</p></div><div className="segmented" aria-label="Chart metric">{(['revenue','profit'] as const).map(mode=><button key={mode} onClick={()=>setChartMode(mode)} className={chartMode===mode?'active':''}>{mode==='revenue'?'Revenue':'Profit'}</button>)}</div></div>
    <div className="chart-total"><strong>{formatCurrency(chartMode==='revenue'?m.revenue:m.grossProfit)}</strong><span>{chartMode==='revenue'?'Total sales':'Gross profit'} this {period==='today'?'day':period}</span></div>
    <div className="chart-container" onMouseLeave={()=>setHover(null)}>
     <svg viewBox="0 0 725 245" preserveAspectRatio="none" role="img" aria-label={`${chartMode} chart for selected period`}>
      <defs><linearGradient id="area" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#b9805c" stopOpacity=".24"/><stop offset="100%" stopColor="#b9805c" stopOpacity=".015"/></linearGradient></defs>
      {[0,1,2,3,4].map(i=>{const y=205-i*43.5;return <g key={i}><line x1="55" y1={y} x2="705" y2={y} stroke="#eee9e4" strokeDasharray="3 4"/><text x="44" y={y+4} textAnchor="end">{i===0?'₹0':formatCurrency(ceiling*i/4,true)}</text></g>})}
      <path d={`${line} L705,205 L55,205 Z`} fill="url(#area)"/>
      <path d={previousLine} fill="none" stroke="#d9c4b6" strokeWidth="2" strokeDasharray="3 5" strokeLinecap="round"/>
      <path d={line} fill="none" stroke="#8b5637" strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round"/>
      {points.map((p,i)=><g key={p.date}>{(i%Math.ceil(points.length/7)===0||i===points.length-1)&&<text x={px(i)} y="232" textAnchor="middle">{p.label}</text>}<rect x={px(i)-23} y="15" width="46" height="195" fill="transparent" onMouseEnter={()=>setHover(i)}/></g>)}
      {hover!==null&&<g><line x1={px(hover)} y1="24" x2={px(hover)} y2="205" stroke="#b9805c" strokeDasharray="4 4"/><circle cx={px(hover)} cy={py(points[hover][chartMode])} r="5" fill="#8b5637" stroke="white" strokeWidth="3"/></g>}
     </svg>
     {hover!==null&&<div className="chart-tooltip" style={{left:`${Math.min(82,Math.max(12,px(hover)/725*100))}%`}}>{points[hover].label}<strong>{formatCurrency(points[hover][chartMode])}</strong></div>}
    </div>
    <div className="chart-legend"><span><i/>This period</span><span><i className="dashed"/>Previous period</span></div>
   </section>
   <div className="focus-column">
    <section className="panel focus-panel"><div className="panel-head"><h2>Today’s focus</h2><span className="focus-count">{m.lowStock+m.expiringProducts.length+today.pendingOrders}</span></div>
     {[{icon:Package,title:'Low stock',description:`${m.lowStock} products need a refill`,view:'inventory',filter:'low'}, {icon:CalendarDays,title:'Expiring soon',description:`${m.expiringProducts.length} products in the next 7 days`,view:'inventory',filter:'expiring'}, {icon:Truck,title:'Pending orders',description:`${today.pendingOrders} ${today.pendingOrders===1?'order needs':'orders need'} your attention`,view:'sales',filter:'Pending'}].map(row=><button className="focus-row" key={row.title} onClick={()=>onNavigate(row.view,row.filter)}><span className="focus-icon"><row.icon size={20}/></span><span><strong>{row.title}</strong><small>{row.description}</small></span><ChevronRight size={16}/></button>)}
    </section>
    <section className="target-panel"><div><h3>Daily sales target</h3><span>{Math.round(today.revenue/target*100)}%</span></div><p><strong>{formatCurrency(today.revenue)}</strong><span> / {formatCurrency(target)}</span></p><div className="progress-track"><div style={{width:`${Math.min(today.revenue/target*100,100)}%`}}/></div><small>{today.revenue>=target?'A good day. You’ve reached your target.':`${formatCurrency(target-today.revenue)} to go. You’ve got this.`}</small></section>
   </div>
   <section className="panel recent-panel"><div className="panel-head"><h2>Recent sales</h2><button className="text-button" onClick={()=>onNavigate('sales')}>View all orders <ArrowRight size={15}/></button></div><div className="table-wrap"><table className="data-table"><thead><tr><th>Order</th><th>Customer</th><th>Items</th><th>Amount</th><th>Payment</th><th>Status</th></tr></thead><tbody>{recent.map(sale=><tr key={sale.id} onClick={()=>onSale(sale)}><td><button className="table-link" onClick={e=>{e.stopPropagation();onSale(sale)}}>#{sale.id}</button></td><td>{data.customers.find(c=>c.id===sale.customerId)?.name||'Walk-in customer'}</td><td className="muted">{sale.items.reduce((n,i)=>n+i.quantity,0)}</td><td className="amount">{formatCurrency(saleTotal(sale))}</td><td>{sale.payment}</td><td><Status status={sale.status}/></td></tr>)}</tbody></table>{!recent.length&&<div className="empty-state">No sales in this period.</div>}</div></section>
   <section className="panel category-panel"><div className="panel-head"><h2>Sales by category</h2></div><div className="category-content"><div className="donut" style={{background:segments.length?`conic-gradient(${segments.join(',')})`:'#eee'}} role="img" aria-label="Sales distribution by category"><div><strong>{formatCurrency(m.revenue,true)}</strong><span>Total sales</span></div></div><div className="category-legend">{categories.slice(0,5).map((cat,i)=><div key={cat.name}><i style={{background:colors[i]}}/><span>{cat.name}</span><strong>{Math.round(cat.percentage)}%</strong></div>)}{categories.length>5&&<small className="muted">+ {categories.length-5} more categories</small>}</div></div><button className="category-footer" onClick={()=>onNavigate('reports')}>Explore your sales breakdown <ArrowUpRight size={15}/></button></section>
  </div>
  <div className="overview-bottom"><span>A little more perspective</span><div><span>Average basket <strong>{formatCurrency(m.averageBasket)}</strong></span><span>Inventory value <strong>{formatCurrency(m.inventoryValue)}</strong></span><span>Net profit <strong>{formatCurrency(m.netProfit)}</strong></span></div></div>
 </>
}
