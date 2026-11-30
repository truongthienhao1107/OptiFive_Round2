// Shared labels for the purchasing board, SKU analysis and historical replay.
const policyNames = {A:'Chính sách đặt hàng hiện tại', B:'EOQ–ROP truyền thống', C:'Dự báo + tối ưu thực tế'};
let boardFilter = 'Tất cả', boardQuery = '', boardSort = 'priority';
let activeComparison = null, comparisonRequest = 0;
const money = value => value == null ? '—' : nf(value) + ' ₫';
const quantity = value => value == null ? '—' : Number(value).toLocaleString('vi-VN',{maximumFractionDigits:2});
const foldText = s => s.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/đ/g,'d');
const badge = status => '<span class="decision-tag ' + (status==='Cần đặt'?'due':status==='Chưa cần đặt'?'hold':'review')+'">'+esc(status)+'</span>';
function resetDecisionViews(state) {
  activeComparison = null;
  comparisonRequest++;
  boardFilter = 'Tất cả'; boardQuery = '';
  for (const control of comparisonForm.elements) control.disabled = false;
  $('sim-results').replaceChildren(); $('sim-details').replaceChildren();
  $('sim-status').textContent = 'Chọn kỳ lịch sử để so sánh ba chính sách.';
  $('adv-out').textContent = 'Tạo báo cáo cho bộ dữ liệu hiện tại.';
  if ($('sc-out')) $('sc-out').replaceChildren();
  scen = null;
  const [day,month,year] = state.summary.sales_to.split('/');
  const iso = year+'-'+month+'-'+day;
  $('sim-start').value = year+'-'+month+'-01';
  $('sim-end').value = iso;
  $('sim-end').max = iso; $('sim-start').max = iso;
  $('sim-sku').innerHTML = '<option value="">Toàn cửa hàng · '+state.skus.length+' SKU</option>'+state.skus.map(x=>'<option value="'+esc(x.sku)+'">'+esc(x.sku+' · '+x.info.name)+'</option>').join('');
  if (state.comparison) {
    const run = state.comparison;
    activeComparison = run;
    $('sim-sku').value = run.sku_filter || '';
    $('sim-start').value = run.start;
    $('sim-end').value = run.end;
    $('sim-target').value = run.target;
    $('sim-status').textContent = 'Kỳ '+run.start+' → '+run.end+' · '+Object.keys(run.details).length+' SKU · '+run.filename;
  }
}
function metric(title,value,note,accent=false) {
  return `<div class="decision-metric ${accent?'accent':''}"><span>${title}</span><strong>${value}</strong><small>${note}</small></div>`;
}
function rOverview() {
  const due = S.skus.filter(x=>x.decision.due);
  const review = S.skus.filter(x=>x.decision.status==='Cần xem xét');
  const total = due.reduce((s,x)=>s+(x.decision.cash??0),0);
  const lacks = due.filter(x=>x.decision.cash==null).length;
  const hold = S.skus.filter(x=>x.decision.status==='Chưa cần đặt');
  const budget = S.global_params.total_budget;
  $('ov-body').innerHTML = `<div class="decision-metrics">
    ${metric('Đến ngưỡng đặt hàng',nf(due.length)+' <em>mặt hàng</em>','Trong '+S.skus.length+' SKU đang theo dõi',true)}
    ${metric('Tiền nhập dự kiến',lacks && lacks===due.length ? 'Chờ đánh giá' : money(total),lacks?'Chưa gồm '+lacks+' SKU chờ xử lý':budget>0?nf(total/budget*100,1)+'% ngân sách '+money(budget):'Tổng tiền hàng đợt nhập này')}
    ${metric('Chưa cần đặt',nf(hold.length)+' <em>mặt hàng</em>',review.length?review.length+' SKU cần xem xét riêng':'Vị thế tồn kho trên ngưỡng đặt lại')}
    </div><section class="decision-board"><div class="decision-bar"><h2>Đề xuất nhập hàng</h2>
    <input id="board-search" type="search" aria-label="Tìm theo tên hoặc mã SKU" placeholder="Tìm theo tên hoặc mã SKU"></div>
    <div class="decision-bar"><div id="board-filters"></div><label>Sắp xếp <select id="board-sort"><option value="priority">Ưu tiên cần đặt</option><option value="cash">Tiền nhập cao nhất</option><option value="sku">Mã SKU</option></select></label></div>
    <div class="scroll" id="board-list"></div><p id="board-count" class="note" role="status"></p></section>`;
  $('board-search').value=boardQuery; $('board-sort').value=boardSort;
  $('board-search').oninput=e=>{boardQuery=e.target.value;renderBoardRows()};
  $('board-sort').onchange=e=>{boardSort=e.target.value;renderBoardRows()};
  const filters = ['Tất cả','Cần đặt','Chưa cần đặt',...(review.length?['Cần xem xét']:[])];
  $('board-filters').innerHTML=filters.map(label=>`<button data-filter="${esc(label)}" aria-pressed="${label===boardFilter}">${label} · ${S.skus.filter(x=>label==='Tất cả'||x.decision.status===label).length}</button>`).join('');
  $('board-filters').onclick=e=>{const b=e.target.closest('button');if(b){boardFilter=b.dataset.filter;for(const f of b.parentNode.children)f.setAttribute('aria-pressed',String(b===f));renderBoardRows()}};
  renderBoardRows();
}
function renderBoardRows(){
  const rows=S.skus.filter(x=>(boardFilter==='Tất cả'||x.decision.status===boardFilter)&&foldText(x.sku+' '+x.info.name).includes(foldText(boardQuery.trim())));
  const rank=x=>x.decision.due?0:x.decision.status==='Cần xem xét'?1:2;
  rows.sort((a,b)=>(boardSort==='priority'?rank(a)-rank(b):boardSort==='cash'?(b.decision.cash??-1)-(a.decision.cash??-1):0)||a.sku.localeCompare(b.sku,'vi',{numeric:true}));
  $('board-list').innerHTML=rows.length?`<table class="decision-table"><thead><tr><th>Sản phẩm</th><th>Quyết định</th><th>Vị thế tồn / Ngưỡng đặt</th><th class="n">Đặt lần này</th><th class="n">Tiền nhập</th></tr></thead><tbody>${rows.map(x=>`<tr class="click" data-sku="${esc(x.sku)}"><td><button class="sku-link">${esc(x.info.name||x.sku)}</button><small>${esc(x.sku)} · ${esc(x.info.category)}</small></td><td>${badge(x.decision.status)}</td><td>${quantity(x.row['Vị thế tồn kho IP'])} / ${nf(x.row['Điểm đặt lại ROP'],1)} ${esc(x.info.unit)}</td><td class="n"><b>${quantity(x.decision.qty)}</b> ${esc(x.info.unit)}</td><td class="n">${money(x.decision.cash)}</td></tr>`).join('')}</tbody></table>`:'<p class="empty">Không có mặt hàng khớp bộ lọc.</p>';
  $('board-count').style.display='none';
}
function decisionHeader(x) {
  return `<div class="decision-callout"><div>${badge(x.decision.status)} <b>${esc(x.info.name||x.sku)}</b></div>
    <p>Vị thế tồn ${quantity(x.row['Vị thế tồn kho IP'])} · Ngưỡng đặt ${nf(x.row['Điểm đặt lại ROP'],1)} · EOQ lý thuyết ${nf(x.row['EOQ Q* (đơn vị)'],1)} ${esc(x.info.unit)}.</p>
    <strong>Đặt lần này: ${quantity(x.decision.qty)} ${esc(x.info.unit)} · ${money(x.decision.cash)}</strong>
    ${x.info.shelf_days==null?'<p>Chưa có HSD còn lại khi nhận để đánh giá giới hạn hạn dùng.</p>':''}</div>`;
}
function comparisonTable(run) {
  const base=run.summary.A;
  return `<div class="scroll"><table class="decision-table sim-summary"><thead><tr><th>Chính sách</th><th class="n">Chi phí (đ)</th><th class="n">So với A</th><th class="n">Đáp ứng</th><th class="n">Đơn phát</th><th class="n">Từ chối</th></tr></thead><tbody>${Object.entries(policyNames).map(([key,name])=>{
      const m=run.summary[key];
      if(!m)return `<tr><td><b>${key} · ${esc(name)}</b></td><td colspan="5">Chưa đủ dữ liệu</td></tr>`;
      const percent=base?.cost>0 && m.saving!=null?' ('+nf(m.saving/base.cost*100,1)+'%)':'';
      return `<tr class="${key===run.winner?'decision-win':''}"><td><b>${key} · ${esc(name)}</b></td><td class="n">${money(m.cost)}</td><td class="n">${key==='A'?'Mốc so sánh':money(m.saving)+percent}</td><td class="n">${m.fill==null?'—':nf(m.fill,2)+'%'}</td><td class="n">${nf(m.orders)}</td><td class="n">${nf(m.rejected)}</td></tr>`;
    }).join('')}</tbody></table></div>`;
}
function simCostChart(run){
  const max=Math.max(1,...Object.values(run.summary).map(m=>m.cost||0));
  return `<div class="sim-chart-plot" role="img" aria-label="Cơ cấu chi phí đặt hàng và lưu kho của từng chính sách">${Object.keys(policyNames).map(key=>{const m=run.summary[key];return `<div class="sim-bar-col"><div class="sim-bar-area">${m?`<div class="sim-stack" style="height:${Math.max(0,m.cost/max)*78}%"><strong>${money(m.cost)}</strong><div class="sim-hold" title="Lưu kho: ${money(m.holding)}" style="flex:${m.holding||0}"></div><div class="sim-order" title="Đặt hàng: ${money(m.ordering)}" style="flex:${m.ordering||0}"></div></div>`:'<span class="note">Thiếu dữ liệu</span>'}</div><b>${key}</b><small>${{A:'Hiện tại',B:'EOQ/ROP',C:'Dự báo + tối ưu'}[key]}</small></div>`}).join('')}</div><div class="sim-legend"><span><i class="sim-order"></i>Chi phí đặt hàng</span><span><i class="sim-hold"></i>Chi phí lưu kho</span></div>`;
}
function simDetailTable(run,filter='all'){
  const keys=filter==='all'?['A','B','C']:[filter];
  const groups=['Chi phí (đ)','Nhu cầu đáp ứng (%)','Tồn cuối ngày TB','Đơn đã phát'];
  return `<table class="decision-table sim-sku-table"><thead><tr><th rowspan="${filter==='all'?2:1}">SKU</th><th rowspan="${filter==='all'?2:1}">Tên sản phẩm</th>${groups.map(g=>`<th colspan="${keys.length}">${g}</th>`).join('')}</tr>${filter==='all'?`<tr>${groups.map(()=>keys.map(k=>`<th class="n">${k}</th>`).join('')).join('')}</tr>`:''}</thead><tbody>${Object.entries(run.details).map(([sku,d])=>{const vals=keys.map(k=>{const m=d.policies[k];return m?[money(m.cost),m.demand>0?nf(100*m.served/m.demand,2)+'%':'—',m.series.length?nf(m.series.reduce((a,b)=>a+b,0)/m.series.length,1)+' '+esc(d.unit):'—',nf(m.orders)]:['—','—','—','—']});return `<tr><td><button type="button" class="sku-link" data-sim-detail="${esc(sku)}">${esc(sku)}</button></td><td>${esc(d.name)}</td>${groups.map((_,i)=>vals.map(v=>`<td class="n">${v[i]}</td>`).join('')).join('')}</tr>`}).join('')}</tbody></table>`;
}
function showComparison(run){
  const missing=Object.entries(run.missing).map(([sku,why])=>esc(sku)+' · '+esc(why));
  const conclusion=run.winner?'Phương án '+run.winner+' có chi phí thấp nhất trong nhóm đạt mục tiêu '+nf(run.target,1)+'%, đủ căn cứ và không có lượt bị từ chối hoặc chờ lô khả thi.':'Chưa có phương án đủ căn cứ, đạt mục tiêu đáp ứng và không có lượt bị từ chối hoặc chờ lô khả thi.';
  $('sim-results').innerHTML=`<section class="decision-board sim-result-board"><div class="decision-bar"><h2>Kết quả tổng hợp (${Object.keys(run.details).length} SKU)</h2><a class="sim-export" href="/api/export">↓ Xuất kết quả Excel</a></div><div class="sim-verdict"><b>${esc(conclusion)}</b><small>Nguồn nhu cầu: ${esc(run.source)}.</small></div>${comparisonTable(run)}${missing.length?'<details class="baseline-note"><summary>Dữ liệu chính sách A chưa đầy đủ</summary><p>'+missing.join(' • ')+'</p></details>':''}</section>
  <section class="card sim-cost"><div class="sim-title"><h2>Cơ cấu chi phí</h2><small>Đặt hàng + lưu kho · không gồm tiền mua</small></div>${simCostChart(run)}<details class="sim-more"><summary>Chi tiết chi phí và lượt chưa thể đặt</summary><div class="scroll"><table><thead><tr><th>Chính sách</th><th>Phí đặt</th><th>Phí lưu kho</th><th>Tiền mua cam kết</th><th>Chờ lô khả thi</th><th>Ngày-SKU thiếu căn cứ ROP</th></tr></thead><tbody>${Object.entries(run.summary).map(([key,m])=>`<tr><td>${key}</td><td>${money(m.ordering)}</td><td>${money(m.holding)}</td><td>${money(m.purchase)}</td><td>${m.blocked}</td><td>${m.provisional_days}</td></tr>`).join('')}</tbody></table></div></details></section>`;
  $('sim-details').innerHTML=`<section class="decision-board sim-detail-board"><div class="decision-bar"><h2>Kết quả chi tiết theo từng SKU</h2><div class="sim-filters" role="group" aria-label="Lọc chính sách">${[['all','Tất cả'],['A','A – Hiện tại'],['B','B – EOQ/ROP'],['C','C – Dự báo + tối ưu']].map(([k,v])=>`<button type="button" data-arm="${k}" aria-pressed="${k==='all'}">${v}</button>`).join('')}</div></div><div class="scroll sim-detail-scroll" id="sim-detail-table">${simDetailTable(run)}</div><details class="sim-more sim-sku-expand" id="sim-detail-panel"><summary>Diễn biến tồn kho và nhật ký theo SKU</summary><label>Sản phẩm <select id="sim-detail-sku">${Object.entries(run.details).map(([sku,x])=>`<option value="${esc(sku)}">${esc(sku+' · '+x.name)}</option>`).join('')}</select></label><div id="sim-sku-detail"></div></details></section>`;
  const panel=$('sim-detail-panel');
  panel.ontoggle=()=>{if(panel.open){renderPolicyDetail(run);}};
  $('sim-detail-sku').onchange=()=>{if(panel.open)renderPolicyDetail(run)};
  $('sim-detail-table').onclick=e=>{const b=e.target.closest('[data-sim-detail]');if(b){$('sim-detail-sku').value=b.dataset.simDetail;panel.open=true;renderPolicyDetail(run);}};
  $('sim-details').querySelector('.sim-filters').onclick=e=>{const b=e.target.closest('[data-arm]');if(!b)return;for(const x of b.parentNode.children)x.setAttribute('aria-pressed',String(x===b));$('sim-detail-table').innerHTML=simDetailTable(run,b.dataset.arm);};
}
function renderPolicyDetail(run){
  const sku=$('sim-detail-sku').value,d=run.details[sku], policies=Object.entries(d.policies);
  $('sim-sku-detail').innerHTML=`<p class="note">Mô hình của C: ${Object.entries(d.models).map(([m,v])=>esc(m+' · '+v)).join(', ')}. ${d.limits_missing.length?'Chưa khai báo: '+esc(d.limits_missing.join(', '))+'.':''}</p>
    <div class="chartbox"><canvas id="sim-chart" aria-label="Tồn cuối ngày của từng chính sách"></canvas></div>
    <div class="scroll"><table><thead><tr><th>Chính sách</th><th>Phí đặt</th><th>Phí lưu kho</th><th>Lượng thiếu</th><th>Lô cảnh báo HSD</th></tr></thead><tbody>
    ${policies.map(([key,m])=>`<tr><td>${key}</td><td>${money(m.ordering)}</td><td>${money(m.holding)}</td><td>${quantity(m.demand-m.served)} ${esc(d.unit)}</td><td>${d.limits_missing.includes('HSD còn lại khi nhận')?'Chưa đánh giá':m.shelf_alerts}</td></tr>`).join('')}</tbody></table></div>
    <section class="inventory-detail" id="inventory-detail"></section>`;
  inventoryPanel(run, sku, d);
  mk('sim-chart',{type:'line',data:{labels:run.dates,datasets:policies.map(([key,m])=>({label:key+' · '+policyNames[key],data:m.series,borderColor:{A:'#96590c',B:'#315c94',C:'#17745c'}[key],borderWidth:2,pointRadius:0}))},options:{responsive:true,maintainAspectRatio:false,animation:false,scales:{x:{ticks:{maxTicksLimit:8}},y:{beginAtZero:true,title:{display:true,text:'Tồn cuối ngày ('+d.unit+')'}}}}});
}
const comparisonForm=document.getElementById('comparison-form');
comparisonForm.onsubmit=async e=>{
  e.preventDefault();
  const token=++comparisonRequest;
  for (const control of comparisonForm.elements) control.disabled = true;
  activeComparison=null;$('sim-status').textContent='Đang tái hiện tồn kho từng ngày…';$('sim-results').replaceChildren(); $('sim-details').replaceChildren();
  try{
    const body={start:$('sim-start').value,end:$('sim-end').value,sku:$('sim-sku').value,target:Number($('sim-target').value)};
    const r=await fetch('/api/policy_comparison',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const j=await r.json();if(token!==comparisonRequest)return;
    if(!r.ok)throw Error(j.error);activeComparison=j;
    $('sim-status').textContent='Kỳ '+j.start+' → '+j.end+' · '+Object.keys(j.details).length+' SKU · '+j.filename;
    showComparison(j);
  }catch(err){if(token===comparisonRequest)$('sim-status').textContent=err.message}
  finally{if(token===comparisonRequest)for(const control of comparisonForm.elements)control.disabled=false}
};
comparisonForm.oninput=()=>{if(activeComparison)$('sim-status').textContent='Đang hiển thị kết quả kỳ '+activeComparison.start+' → '+activeComparison.end+'. Chạy lại để áp dụng lựa chọn mới.'};

function decisionGroups(policies) {
  const groups = [];
  for (const [policy, metrics] of policies) {
    let previous;
    for (const [day, status, qty, reason] of metrics.events) {
      const consecutive = previous && Date.parse(day) - Date.parse(previous.days.at(-1)) === 86400000;
      if (status === 'Từ chối' && consecutive && previous.status === status &&
          previous.qty === qty && previous.reason === reason) {
        previous.days.push(day);
      } else {
        previous = {policy, days:[day], status, qty, reason};
        groups.push(previous);
      }
    }
  }
  return groups.sort((a,b) => a.days[0].localeCompare(b.days[0]));
}

function inventoryPanel(run, sku, detail) {
  const root = $('inventory-detail');
  const arms = Object.entries(detail.policies);
  const date = iso => iso.split('-').reverse().join('/');
  const unit = esc(detail.unit);
  root.innerHTML = `<h3>Chi tiết mô phỏng tồn kho</h3><header><strong>${esc(sku+' · '+detail.name)}</strong>
    <div>Kỳ mô phỏng: ${date(run.start)} – ${date(run.end)}</div>
    <div>Mô hình phương án C: ${esc(Object.entries(detail.models).map(([month,name])=>month+' · '+name).join(', '))}</div></header>
    <div class="sim-filters modes"><button type="button" data-mode="stock">Diễn biến tồn kho theo ngày</button>
    <button type="button" data-mode="events">Nhật ký quyết định đặt hàng</button></div>
    <label>Chính sách <select class="arm"><option value="all">Tất cả</option>${arms.map(([p])=>`<option>${p}</option>`).join('')}</select></label>
    <label class="zero-filter"><input type="checkbox"> Chỉ hiện ngày hết tồn kho</label>
    <div class="results"></div><footer><span aria-live="polite"></span><button type="button" data-step="-1">Trang trước</button><button type="button" data-step="1">Trang sau</button></footer>
    <details class="assessment" open><summary>Đánh giá theo mục tiêu đáp ứng ${nf(run.target,2)}%</summary>
    <div class="scroll"><table><thead><tr><th>Chính sách</th><th>Phí đặt + lưu kho</th><th>Lượng thiếu</th><th>Đáp ứng</th><th>Kết quả</th></tr></thead><tbody>${arms.map(([p,m])=>{
      const fill=m.demand ? 100*m.served/m.demand : null;
      const result=fill===null?'Chưa có nhu cầu':fill<run.target?'Chưa đạt mục tiêu':m.rejected||m.blocked||m.provisional_days?'Đạt mục tiêu · còn vướng điều kiện đặt hàng':'Đạt mục tiêu · đủ điều kiện so chi phí';
      return `<tr><td>${p}</td><td>${money(m.cost)}</td><td>${quantity(m.demand-m.served)} ${unit}</td><td>${fill===null?'—':nf(fill,2)+'%'}</td><td>${result}</td></tr>`;
    }).join('')}</tbody></table></div><p>B đặt theo lô EOQ cố định và từ chối lô vi phạm ràng buộc. C dùng dự báo và chọn lượng đặt khả thi. Chênh lệch phản ánh tác động kết hợp của hai cơ chế.</p></details>`;
  let mode='stock', page=0;
  const filter=root.querySelector('.arm'), zero=root.querySelector('input');
  const draw=()=>{
    const selected=arms.filter(([p])=>filter.value==='all'||filter.value===p);
    const stock=mode==='stock';
    root.querySelector('.zero-filter').hidden=!stock;
    root.querySelectorAll('[data-mode]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.mode===mode));
    const rows=stock?run.dates.map((day,i)=>({day,i})).filter(({i})=>!zero.checked||selected.some(([,m])=>m.series[i]===0)):decisionGroups(selected);
    const pages=Math.max(1,Math.ceil(rows.length/7));
    page=Math.min(pages-1,Math.max(0,page));
    const headings=stock?['Ngày',...selected.map(([p])=>p+' · '+unit)]:['Ngày quyết định','Chính sách','Quyết định','Lượng đề xuất','Chi tiết'];
    const body=rows.slice(page*7,page*7+7).map(row=>{
      if(stock) return '<tr><td>'+esc(row.day)+'</td>'+selected.map(([,m])=>{
        const q=m.series[row.i], ss=m.safety?.[row.i];
        const state=q===0?'zero':ss!=null&&q<ss?'low':'';
        return `<td class="${state}" title="${state==='low'?'Dưới tồn an toàn ('+quantity(ss)+' '+unit+')':state==='zero'?'Hết tồn kho':''}">${quantity(q)}</td>`;
      }).join('')+'</tr>';
      const {policy,days,status,qty,reason}=row;
      const many=days.length>1;
      const arrival=/^Nhận (\d{2})\/(\d{2})\/(\d{4})$/.exec(reason);
      const later=arrival&&[arrival[3],arrival[2],arrival[1]].join('-')>run.end;
      return `<tr><td>${date(days[0])}${many?' – '+date(days.at(-1)):''}</td><td>${policy}</td><td>${many?days.length+' lượt bị từ chối':esc(status)}</td><td>${status==='Chờ phương án'?'—':quantity(qty)+' '+unit+(many?'/lượt':'')}</td><td>${later?'Dự kiến '+esc(reason.toLowerCase())+' · Hàng về sau kỳ mô phỏng':esc(reason)}${many?'<details><summary>Xem từng ngày</summary>'+days.map(d=>date(d)+' · '+quantity(qty)+' '+unit).join('<br>')+'</details>':''}</td></tr>`;
    }).join('');
    root.querySelector('.results').innerHTML='<div class="scroll"><table><thead><tr>'+headings.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+ (body||'<tr><td colspan="'+headings.length+'">Không có dữ liệu phù hợp.</td></tr>')+'</tbody></table></div>';
    root.querySelector('footer span').textContent=(rows.length?'Hiển thị '+(page*7+1)+'–'+Math.min(rows.length,page*7+7)+' / '+rows.length:'0')+(stock?' ngày':' dòng sự kiện')+' · Trang '+(page+1)+'/'+pages;
    root.querySelector('[data-step="-1"]').disabled=page===0;
    root.querySelector('[data-step="1"]').disabled=page===pages-1;
  };
  root.onclick=e=>{
    const b=e.target.closest('button');
    if(!b)return;
    if(b.dataset.mode){mode=b.dataset.mode;page=0;}
    if(b.dataset.step)page+=Number(b.dataset.step);
    draw();
  };
  root.onchange=()=>{page=0;draw();};
  draw();
}
