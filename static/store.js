const pages = {cart:"购物车", orders:"我的订单", products:"浏览商品", detail:"商品详情", coupons:"优惠券", account:"我的资料"};
const panel = $("panel");
const change = (method, url, data) => api(url, {method, body:JSON.stringify(data)});
const post = (url, data = {}) => change("POST", url, data);
const patch = (url, data) => change("PATCH", url, data);
let currentView = 0;

function action(label, fn) {
  const button = elem("button", "", label);
  button.onclick = async () => {
    button.disabled = true;
    $("panel-error").textContent = "";
    try { await fn(); }
    catch (error) { $($("store").open ? "panel-error" : "status").textContent = error.message; }
    finally { button.disabled = false; }
  };
  return button;
}

function line(title, ...children) {
  const box = elem("article", "line");
  box.append(elem("b","",title), ...children);
  return box;
}

function row(...nodes) {
  const controls = elem("div","row");
  controls.append(...nodes);
  return controls;
}

function input(label, value = "") {
  const field = elem("input");
  field.value = value || "";
  field.placeholder = label;
  field.setAttribute("aria-label",label);
  return field;
}

async function products(view, query = "", page = 1, category = "", budget = "") {
  const params = new URLSearchParams({page_size:12, page, keyword:query, category_id:category});
  if (budget) params.set("budget",budget);
  const [result, groups] = await Promise.all([api("/products?"+params),api("/categories")]);
  const search = input("商品名或品牌", query);
  const cap = input("最高价",budget);
  cap.type = "number"; cap.min = "0";
  const group = elem("select");
  group.setAttribute("aria-label","商品分类");
  group.add(new Option("全部分类",""));
  groups.items.forEach(g=>group.add(new Option(g.name,g.category_id)));
  group.value=category;
  const submit = () => showPage("products",search.value.trim(),1,group.value,cap.value);
  for(const field of [search,cap]) field.onkeydown=e=>{if(e.key==="Enter")submit()};
  group.onchange=submit;
  view.append(row(search,action("搜索",submit)),row(group,cap,action("重置",()=>showPage("products"))));
  view.append(elem("p","","共 "+result.total+" 件 · 第 "+page+" / "+Math.max(1,Math.ceil(result.total/12))+" 页"));
  renderCards(view, {type:"product_cards", items:result.items});
  if (!result.total) view.append("没有匹配的商品");
  const controls = row();
  const turn = n=>showPage("products",query,n,category,budget);
  if (page > 1) controls.append(action("上一页", () => turn(page-1)));
  if (page * 12 < result.total) controls.append(action("下一页", () => turn(page+1)));
  view.append(controls);
}

async function detail(view, id, match = null) {
  const path = "/products/" + encodeURIComponent(id);
  const [product, variants, reviews] = await Promise.all([api(path), api(path + "/skus"), api(path + "/reviews")]);
  const box = line(product.name, elem("p","",product.description));
  if (product.image_url) {
    const image = elem("img");
    image.alt = product.name;
    image.src = product.image_url;
    box.prepend(image);
  }
  const options = elem("select");
  options.setAttribute("aria-label","商品规格");
  for (const sku of variants.items) {
    const option = new Option(sku.skuName + " · ¥" + sku.price + " · 剩 " + sku.stockQuantity, sku.skuId);
    option.disabled = sku.stockQuantity < 1;
    options.add(option);
  }
  if (match) {
    const live = variants.items.find(s => s.skuId === match.skuId && s.stockQuantity > 0
      && s.skuName === match.matched_spec && Number(s.price) === Number(match.price));
    if (live) options.value = live.skuId;
    else {
      options.selectedIndex = -1;
      box.append(elem("p", "", "推荐规格已变更，请重新确认价格和库存。"));
    }
  }
  if (variants.total) box.append(options);
  else box.append(elem("strong","","¥" + product.price + " · 剩 " + product.stock));
  const add = action("加入购物车", async () => {
    if ((match || variants.total) && !options.value) throw new Error("请重新选择有货的规格");
    await post("/cart/items", {product_id:id, sku_id:options.value, quantity:1});
    await showPage("cart");
  });
  add.disabled = product.stockStatus !== "in_stock";
  box.append(row(add,action("继续选购", () => showPage("products"))));
  view.append(box);
  for (const r of reviews.items) {
    const review = line(r.rating + " 星",elem("p","",r.content));
    if (r.merchant_reply) review.append(elem("small","","商家回复 · " + r.merchant_reply));
    view.append(review);
  }
}

async function cart(view) {
  const [data, price] = await Promise.all([api("/cart"),api("/cart/discount-preview")]);
  if (!data.items.length) {
    view.append("购物车还没有商品", action("浏览商品", () => showPage("products")));
    return;
  }
  for (const item of data.items) {
    const url = "/cart/items/" + item.cart_item_id;
    const update = async body => { await patch(url, body); await showPage("cart"); };
    const buttons = row(
      action(item.selected ? "取消勾选" : "选中", () => update({selected:!item.selected})),
      action("−", () => update({quantity:item.quantity-1})),
      elem("span","",item.quantity),
      action("+", () => update({quantity:item.quantity+1})),
      action("移除", async () => { await change("DELETE",url); await showPage("cart"); })
    );
    buttons.children[1].disabled = item.quantity <= 1;
    view.append(line(item.name,elem("small","",item.merchantName + " · ¥" + item.price + (item.stockStatus === "in_stock" ? "" : " · 缺货")),buttons));
  }
  const total = line("选中 " + data.summary.selectedCount + " 件 · 合计 ¥" + price.total_amount);
  for (const discount of price.lines) total.append(elem("p","",discount.name + "  −¥" + discount.amount));
  const key = crypto.randomUUID();
  const checkout = action("确认下单",async () => {
    if (!confirm("应付 ¥" + price.pay_amount + "，确认提交订单？")) return;
    await post("/orders:checkout", {client_request_id:key,cart_item_ids:data.items.filter(i => i.selected).map(i => i.cart_item_id)});
    await showPage("orders");
  });
  checkout.disabled = !data.summary.selectedCount;
  total.append(elem("strong","","应付 ¥" + price.pay_amount),row(checkout,action("领取优惠券",() => showPage("coupons"))));
  view.append(total);
}

async function orders(view) {
  const labels = {pending_payment:"待付款", pending_ship:"待发货", shipped:"待收货", completed:"已完成", canceled:"已取消", closed_timeout:"已超时"};
  const {items} = await api("/orders");
  if (!items.length) view.append("暂时没有订单");
  for (const order of items) {
    const url = "/orders/" + order.order_id;
    const box = line(order.merchant_name + " · " + (labels[order.status] || order.status),elem("small","",order.order_id));
    for (const item of order.items) {
      box.append(elem("p","",item.name + " × " + item.quantity));
      if (order.status === "completed" && !item.reviewed) {
        box.append(action("评价商品", async () => {
          const rating = Number(prompt("评分 1 到 5 星", "5"));
          if (!(rating >= 1 && rating <= 5)) return;
          const content = prompt("分享你的使用体验");
          if (!content?.trim()) return;
          await post(url + "/items/" + item.order_item_id + ":review",{rating,content});
          await showPage("detail",item.product_id);
        }));
      }
    }
    const controls = row();
    function addTask(label, suffix) {
      controls.append(action(label, async () => {
        if (!confirm("确认" + label + "？")) return;
        await post(url + suffix);
        await showPage("orders");
      }));
    }
    if (order.status === "pending_payment") { addTask("模拟支付",":pay"); addTask("取消订单",":cancel"); }
    if (order.status === "shipped") addTask("确认收货",":confirm-receipt");
    box.append(elem("strong","","应付 ¥" + order.pay_amount),controls);
    view.append(box);
  }
}

async function coupons(view) {
  const [available, mine, promos] = await Promise.all([api("/coupons/available"),api("/coupons/mine"),api("/promotions")]);
  for (const c of available.items) view.append(line(c.name,action("领取", async () => {
    await post("/coupons/" + c.coupon_id + ":claim");
    await showPage("coupons");
  })));
  const states = {used:"已使用",unused:"待使用",expired:"已过期"};
  for (const c of mine.items) view.append(line(c.coupon.name,elem("small","",states[c.status])));
  for (const p of promos.items) view.append(line(p.name,elem("small","","满足门槛后自动参与")));
  view.append(action("去购物车查看优惠",() => showPage("cart")));
}

async function account(view) {
  const me = await api("/account/profile");
  const nickname = input("昵称",me.display_name);
  const phone = input("手机号",me.phone);
  const email = input("邮箱",me.email);
  view.append(line(me.username,nickname,phone,email,action("保存资料", async () => {
    const saved = await patch("/account/profile", {nickname:nickname.value,phone:phone.value,email:email.value});
    $("who").textContent = saved.display_name;
    $("store").close();
  })), action("退出登录", logout));
  const m = await api("/memory");
  const refresh = () => showPage("account");
  const toggle = async (enabled,learn) => { await patch("/memory",{enabled,learn}); await refresh(); };
  const kind = document.createElement("select");
  for (const [key,title] of Object.entries({like:"喜欢",avoid:"不喜欢",size:"鞋码",budget:"预算",feature:"特点"})) kind.add(new Option(title,key));
  const cat = input("类别，如鞋、手机、耳机","通用"), value=input("偏好值，如耐克");
  view.append(line("长期购物记忆",elem("p","","自动学习会记录导购互动和稳定偏好，并使用历史订单辅助排序。输入「这次」仅使用当前会话。"),
    row(action(m.enabled?"关闭记忆":"开启记忆",()=>toggle(!m.enabled,false)),action(m.learn?"停止自动学习":"开启自动学习",()=>toggle(true,!m.learn))),
    row(kind,cat,value,action("保存偏好",async()=>{await post("/memory",{category:cat.value,kind:kind.value,value:value.value.trim()});await refresh();}))));
  for (const x of m.items) {
    const edit=input(x.label,x.value);
    view.append(line(x.category+" · "+x.label+" · "+x.source+" · 召回 "+x.hits+" 次",row(edit,
      action("更新",async()=>{await patch("/memory/"+x.id,{category:x.category,kind:x.kind,value:edit.value.trim()});await refresh();}),
      action("删除",async()=>{await api("/memory/"+x.id,{method:"DELETE"});await refresh();}))));
  }
  view.append(action("清空记忆并关闭自动学习",async()=>{if(confirm("清空全部长期偏好和行为记录？原始对话和订单会保留。")){await api("/memory",{method:"DELETE"});await refresh();}}));
}

async function showPage(name, ...args) {
  if (!pages[name]) return;
  const version = ++currentView;
  $("panel-title").textContent = pages[name];
  $("panel-error").textContent = "";
  panel.textContent = "加载中…";
  if (!$("store").open) $("store").showModal();
  const view = document.createDocumentFragment();
  try {
    await ({products, detail, cart, coupons, orders, account})[name](view,...args);
    if (version === currentView) {
      panel.replaceChildren(view);
      $("store").scrollTop = 0;
    }
  } catch (error) {
    if (version === currentView) panel.textContent = error.message;
  }
}
$("close-store").onclick = () => $("store").close();
for (const b of document.querySelectorAll("[data-page]")) b.onclick = () => showPage(b.dataset.page);
