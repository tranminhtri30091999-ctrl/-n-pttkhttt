const CART_KEY = 'milkyLeafCart';
const money = value => new Intl.NumberFormat('vi-VN', { maximumFractionDigits: 0 }).format(Number(value) || 0) + 'đ';
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));

function readCart() {
  try { const cart = JSON.parse(localStorage.getItem(CART_KEY) || '[]'); return Array.isArray(cart) ? cart : []; }
  catch (_) { return []; }
}
function writeCart(cart) { localStorage.setItem(CART_KEY, JSON.stringify(cart)); updateCartCount(); }
function updateCartCount() {
  const count = readCart().reduce((sum, item) => sum + (Number(item.quantity) || 0), 0);
  document.querySelectorAll('.cart-count').forEach(node => { node.textContent = String(count); });
}
function toast(message, type = 'success') {
  let region = document.querySelector('.toast-region');
  if (!region) { region = document.createElement('div'); region.className = 'toast-region'; region.setAttribute('aria-live', 'polite'); document.body.append(region); }
  const node = document.createElement('div'); node.className = `toast toast-${type}`; node.textContent = message; region.append(node);
  requestAnimationFrame(() => node.classList.add('toast-visible'));
  setTimeout(() => { node.classList.remove('toast-visible'); setTimeout(() => node.remove(), 250); }, 3200);
}
function stockText(stock) { return Number(stock) > 0 ? `Còn ${Number(stock)} sản phẩm` : 'Tạm hết hàng'; }
function updateStockDisplay(product) {
  document.querySelectorAll(`.product-card[data-product-id="${Number(product.id)}"]`).forEach(card => {
    const stock = card.querySelector('[data-stock]');
    if (stock) stock.textContent = stockText(product.stock);
    const button = card.querySelector('[data-add-product]');
    if (button) button.disabled = Number(product.stock) <= 0;
  });
  const detail = document.querySelector(`[data-product-detail="${Number(product.id)}"]`);
  if (detail) {
    const stock = detail.querySelector('[data-stock]');
    if (stock) stock.textContent = stockText(product.stock);
    const quantity = detail.querySelector('[data-detail-quantity]');
    const button = detail.querySelector('[data-detail-add]');
    if (quantity) { quantity.max = String(product.stock); if (Number(quantity.value) > product.stock) quantity.value = String(product.stock || 1); quantity.disabled = Number(product.stock) <= 0; }
    if (button) button.disabled = Number(product.stock) <= 0;
  }
}
async function fetchJSON(url, options = {}) {
  const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store', ...options });
  let data;
  try { data = await response.json(); } catch (_) { throw new Error('Phản hồi máy chủ không hợp lệ.'); }
  return { response, data };
}
async function fetchCurrentProduct(productId) {
  const { response, data } = await fetchJSON(`/api/products/${Number(productId)}`);
  if (!response.ok || !data.ok) throw new Error(data.error || 'Không thể cập nhật tồn kho.');
  updateStockDisplay(data.product);
  return data.product;
}
async function addToCart(product, quantity = 1) {
  try {
    // The cart does not reserve stock. Recheck live stock and total requested quantity before adding.
    const current = await fetchCurrentProduct(product.id);
    const cart = readCart();
    const existing = cart.find(item => Number(item.product_id) === Number(current.id));
    const inCart = existing ? Number(existing.quantity) : 0;
    const requested = inCart + Number(quantity);
    if (!Number.isInteger(Number(quantity)) || Number(quantity) <= 0) { toast('Vui lòng chọn số lượng hợp lệ.', 'error'); return false; }
    if (requested > Number(current.stock)) {
      const canAdd = Math.max(0, Number(current.stock) - inCart);
      toast(`Kho còn ${current.stock}; giỏ đã có ${inCart}. Bạn chỉ có thể thêm tối đa ${canAdd} sản phẩm nữa.`, 'error');
      return false;
    }
    if (existing) existing.quantity = requested;
    else cart.push({ product_id: current.id, quantity: Number(quantity) });
    writeCart(cart);
    toast(`${current.name} đã được thêm vào giỏ hàng.`);
    return true;
  } catch (error) { toast(error.message, 'error'); return false; }
}
function productImageMarkup(product, detail = false) {
  return product.image_url ? `<img src="${escapeHtml(product.image_url)}" alt="${escapeHtml(product.name)}" ${detail ? 'class="detail-product-image"' : ''}>` : '🧋';
}
function attachImageFallback(container) {
  container.querySelectorAll('img').forEach(image => image.addEventListener('error', () => { const span = document.createElement('span'); span.textContent = '🧋'; image.replaceWith(span); }));
}
function productCard(product) {
  const card = document.createElement('article'); card.className = 'product-card'; card.dataset.productId = product.id;
  card.innerHTML = `<a href="/client/product/${Number(product.id)}"><div class="product-image">${productImageMarkup(product)}</div></a><p class="category-label">${escapeHtml(product.category)}</p><h3><a href="/client/product/${Number(product.id)}">${escapeHtml(product.name)}</a></h3><p class="price">${money(product.price)}</p><p class="stock" data-stock>${stockText(product.stock)}</p><div class="card-actions"><a class="btn btn-secondary" href="/client/product/${Number(product.id)}">Chi tiết</a><button class="btn btn-small" type="button" data-add-product ${product.stock <= 0 ? 'disabled' : ''}>Thêm vào giỏ</button></div>`;
  attachImageFallback(card);
  card.querySelector('[data-add-product]').addEventListener('click', event => { const button = event.currentTarget; button.disabled = true; addToCart(product).finally(() => { button.disabled = Number(card.querySelector('[data-stock]')?.textContent?.match(/\d+/)?.[0] || 0) <= 0; }); });
  return card;
}
async function getProducts(params = '') {
  const { response, data } = await fetchJSON(`/api/products${params}`);
  if (!response.ok || !data.ok) throw new Error(data.error || 'Không thể tải sản phẩm.');
  return data.products;
}
async function loadCategories(select) {
  if (!select) return;
  try {
    const { response, data } = await fetchJSON('/api/products/categories'); if (!response.ok || !data.ok) return;
    const selected = new URLSearchParams(location.search).get('category') || '';
    select.replaceChildren(new Option('Tất cả danh mục', ''), ...data.categories.map(category => new Option(category, category)));
    select.value = selected;
  } catch (_) {}
}
async function loadProductList() {
  const container = document.querySelector('[data-product-list]'), featured = document.querySelector('[data-featured-products]'), filter = document.querySelector('[data-product-filter]');
  if (!container && !featured) return;
  const render = async (params = '') => {
    const target = container || featured;
    try {
      const products = await getProducts(params);
      if (!products.length) { target.innerHTML = '<p class="empty-state">Không tìm thấy sản phẩm phù hợp.</p>'; return; }
      target.replaceChildren(...(container ? products : products.slice(0, 4)).map(productCard));
    } catch (error) { target.innerHTML = `<p class="error-message">${escapeHtml(error.message)}</p>`; }
  };
  if (filter) {
    await loadCategories(filter.elements.category);
    const query = new URLSearchParams(location.search);
    ['q', 'category', 'min_price', 'max_price'].forEach(key => { if (query.has(key)) filter.elements[key].value = query.get(key); });
    filter.addEventListener('submit', event => {
      event.preventDefault(); const values = new URLSearchParams(new FormData(filter));
      [...values.keys()].forEach(key => { if (!values.get(key)) values.delete(key); });
      const search = values.toString(); history.replaceState(null, '', search ? `?${search}` : location.pathname); render(search ? `?${search}` : '');
    });
    await render(location.search);
  } else await render();
}
async function loadProductDetail() {
  const container = document.querySelector('[data-product-detail]'); if (!container) return;
  try {
    const product = await fetchCurrentProduct(container.dataset.productDetail);
    container.innerHTML = `<article class="product-detail"><div class="product-image detail-image">${productImageMarkup(product, true)}</div><div><p class="category-label">${escapeHtml(product.category)}</p><h1>${escapeHtml(product.name)}</h1><p class="price detail-price">${money(product.price)}</p><p>${escapeHtml(product.description || 'Sản phẩm tươi ngon được pha chế tại Milky Leaf.')}</p><p class="stock" data-stock>${stockText(product.stock)}</p><label class="quantity-label">Số lượng<input type="number" min="1" max="${Number(product.stock)}" value="1" data-detail-quantity ${product.stock <= 0 ? 'disabled' : ''}></label><button class="btn btn-primary" type="button" data-detail-add ${product.stock <= 0 ? 'disabled' : ''}>Thêm vào giỏ hàng</button></div></article>`;
    attachImageFallback(container);
    container.querySelector('[data-detail-add]').addEventListener('click', async event => {
      const button = event.currentTarget, quantity = Number(container.querySelector('[data-detail-quantity]').value);
      button.disabled = true;
      try { await addToCart(product, quantity); }
      finally { button.disabled = Number(container.querySelector('[data-detail-quantity]')?.disabled) || false; }
    });
  } catch (error) { container.innerHTML = `<p class="error-message">${escapeHtml(error.message)} <a href="/client/storeproduct.html">Quay lại danh sách</a></p>`; }
}
async function refreshVisibleStock() {
  try {
    const products = await getProducts();
    products.forEach(updateStockDisplay);
    const detail = document.querySelector('[data-product-detail]');
    if (detail) {
      const product = products.find(item => item.id === Number(detail.dataset.productDetail));
      if (product) updateStockDisplay(product);
    }
  } catch (_) {}
}
async function loadCart() {
  const container = document.querySelector('[data-cart-items]'); if (!container) return;
  const cart = readCart();
  if (!cart.length) { container.innerHTML = '<p class="empty-state">Giỏ hàng đang trống. <a href="/client/storeproduct.html">Khám phá sản phẩm</a></p>'; document.querySelector('[data-cart-total]').textContent = money(0); return; }
  try {
    const products = await Promise.all(cart.map(async item => {
      try { const product = await fetchCurrentProduct(item.product_id); return { ...product, quantity: Number(item.quantity) }; } catch (_) { return null; }
    }));
    const valid = products.filter(Boolean);
    if (valid.length !== cart.length) writeCart(cart.filter(item => valid.some(product => product.id === Number(item.product_id))));
    let total = 0;
    container.replaceChildren(...valid.map(product => {
      const line = product.price * product.quantity; total += line;
      const row = document.createElement('article'); row.className = 'cart-item';
      row.innerHTML = `<div class="cart-product-icon">🧋</div><div class="cart-product-info"><h3>${escapeHtml(product.name)}</h3><p class="price">${money(product.price)} / ly</p><p class="stock">${product.stock < product.quantity ? `Chỉ còn ${product.stock} sản phẩm; hãy cập nhật số lượng` : stockText(product.stock)}</p></div><label class="quantity-label">SL<input type="number" min="1" max="99" value="${product.quantity}" aria-label="Số lượng"></label><strong>${money(line)}</strong><button class="remove-button" type="button">Xóa</button>`;
      row.querySelector('input').addEventListener('change', event => {
        const quantity = Math.min(99, Math.max(1, Number(event.target.value) || 1));
        if (quantity > product.stock) { toast(`Kho còn ${product.stock} sản phẩm.`, 'error'); event.target.value = String(Math.min(product.quantity, product.stock) || 1); return; }
        writeCart(readCart().map(item => Number(item.product_id) === product.id ? { ...item, quantity } : item)); loadCart();
      });
      row.querySelector('.remove-button').addEventListener('click', () => { writeCart(readCart().filter(item => Number(item.product_id) !== product.id)); loadCart(); });
      return row;
    }));
    document.querySelector('[data-cart-total]').textContent = money(total);
  } catch (_) { container.innerHTML = '<p class="error-message">Không thể tải giỏ hàng. Vui lòng tải lại trang.</p>'; }
}
function setupOrderForm() {
  const form = document.querySelector('[data-order-form]'); if (!form) return;
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const message = document.querySelector('[data-order-message]'), cart = readCart();
    if (!cart.length) { message.textContent = 'Giỏ hàng đang trống.'; message.className = 'status-message error-message'; toast(message.textContent, 'error'); return; }
    const button = form.querySelector('[type="submit"]'); button.disabled = true; message.textContent = 'Đang gửi đơn hàng…'; message.className = 'status-message';
    const payload = Object.fromEntries(new FormData(form)); payload.items = cart.map(item => ({ product_id: Number(item.product_id), quantity: Number(item.quantity) }));
    try {
      const { response, data } = await fetchJSON('/api/client/orders', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      if (response.status === 401) { toast('Vui lòng đăng nhập bằng tài khoản khách hàng để đặt hàng.', 'error'); setTimeout(() => { location.href = '/client/login.html'; }, 900); return; }
      if (!response.ok || !data.ok) {
        if (data.product_id && Number.isFinite(Number(data.available_stock))) {
          const item = cart.find(entry => Number(entry.product_id) === Number(data.product_id));
          if (item && Number(item.quantity) > Number(data.available_stock)) {
            item.quantity = Number(data.available_stock);
            writeCart(cart.filter(entry => Number(entry.quantity) > 0));
            await loadCart();
          }
        }
        await refreshVisibleStock();
        throw new Error(data.error || 'Không thể đặt hàng.');
      }
      localStorage.removeItem(CART_KEY); updateCartCount();
      message.className = 'status-message success-message'; message.textContent = `Đặt hàng thành công! Mã đơn #${data.order_id} — ${money(data.total)}.`;
      form.reset(); await loadCart(); await refreshVisibleStock();
      toast('Đặt hàng thành công! Tồn kho đã được cập nhật.');
      window.dispatchEvent(new Event('inventory-updated'));
    } catch (error) { message.className = 'status-message error-message'; message.textContent = error.message; toast(error.message, 'error'); }
    finally { button.disabled = false; }
  });
}
async function loadOrderHistory() {
  const list = document.querySelector('[data-order-list]'), message = document.querySelector('[data-orders-message]'); if (!list) return;
  try {
    const { response, data } = await fetchJSON('/api/client/orders');
    if (response.status === 401) { message.innerHTML = 'Vui lòng <a href="/client/login.html">đăng nhập</a> để xem lịch sử đơn hàng.'; return; }
    if (!response.ok || !data.ok) throw new Error(data.error || 'Không thể tải lịch sử đơn hàng.');
    if (!data.orders.length) { message.textContent = 'Bạn chưa có đơn hàng nào.'; return; }
    message.textContent = '';
    list.replaceChildren(...data.orders.map(order => {
      const card = document.createElement('article'); card.className = 'order-card';
      const items = order.items.map(item => `<li>${escapeHtml(item.name || `Sản phẩm #${item.product_id}`)} × ${Number(item.quantity)} — ${money(item.price * item.quantity)}</li>`).join('');
      const cancel = order.status === 'pending' ? `<button class="btn btn-secondary" data-cancel-order="${Number(order.id)}">Hủy đơn</button>` : '';
      card.innerHTML = `<div class="order-heading"><h2>Đơn hàng #${Number(order.id)}</h2><span class="role-badge">${escapeHtml(order.status)}</span></div><p class="muted">${escapeHtml(order.created_at || '')}</p><ul>${items}</ul><p><strong>Tổng cộng: ${money(order.total)}</strong></p><p class="small">Giao đến: ${escapeHtml(order.customer_name)}, ${escapeHtml(order.phone)} — ${escapeHtml(order.delivery_address)}</p>${cancel}`;
      return card;
    }));
  } catch (error) { message.className = 'status-message error-message'; message.textContent = error.message; }
}
async function logout() { await fetch('/admin/logout', { method: 'POST', credentials: 'same-origin' }); location.href = '/client/login.html'; }
async function refreshAuthUI() {
  const container = document.querySelector('.auth-actions'); if (!container) return;
  try {
    const { response, data } = await fetchJSON('/admin/me'); if (!response.ok) return;
    const name = document.createElement('span'); name.className = 'user-name'; name.textContent = data.user.username;
    const button = document.createElement('button'); button.className = 'btn btn-secondary'; button.type = 'button'; button.textContent = 'Đăng xuất'; button.addEventListener('click', logout);
    container.replaceChildren(name, button);
  } catch (_) {}
}
document.addEventListener('click', async event => {
  const button = event.target.closest('[data-cancel-order]'); if (!button) return;
  const id = Number(button.dataset.cancelOrder); if (!confirm(`Bạn muốn hủy đơn hàng #${id}?`)) return; button.disabled = true;
  try {
    const { response, data } = await fetchJSON(`/api/client/orders/${id}/cancel`, { method: 'POST' });
    if (!response.ok || !data.ok) throw new Error(data.error || 'Không thể hủy đơn.');
    toast('Đơn hàng đã hủy và tồn kho đã được hoàn lại.'); await loadOrderHistory(); await refreshVisibleStock();
  } catch (error) { toast(error.message, 'error'); button.disabled = false; }
});
document.addEventListener('DOMContentLoaded', () => {
  updateCartCount(); refreshAuthUI(); loadProductList(); loadProductDetail(); loadCart(); setupOrderForm(); loadOrderHistory();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshVisibleStock(); });
  window.addEventListener('focus', refreshVisibleStock); window.addEventListener('inventory-updated', refreshVisibleStock);
  window.addEventListener('storage', event => { if (event.key === CART_KEY) { updateCartCount(); loadCart(); } });
  setInterval(() => { if (!document.hidden) refreshVisibleStock(); }, 15000);
});
