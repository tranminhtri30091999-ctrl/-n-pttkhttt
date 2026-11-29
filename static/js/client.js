async function logout() {
  await fetch('/admin/logout', { method: 'POST', credentials: 'same-origin' });
  window.location.href = 'login.html';
}

// Gọi API JSON dùng chung: tự chuyển hướng khi chưa đăng nhập.
async function api(url, options) {
  const response = await fetch(url, Object.assign({
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' }
  }, options || {}));
  if (response.status === 401) {
    window.location.href = 'login.html';
    throw new Error('unauthorized');
  }
  return response.json();
}

async function refreshAuthUI() {
  const container = document.querySelector('.auth-actions');
  if (!container) return;
  try {
    const response = await fetch('/admin/me', { credentials: 'same-origin' });
    if (!response.ok) return;
    const data = await response.json();
    const user = data.user;
    let html = '<span class="user-name">' + user.username + '</span>';
    if (user.role === 'admin') {
      html += '<a class="btn btn-secondary" href="/staff/orders.html">Admin</a>';
    } else if (user.role === 'staff') {
      html += '<a class="btn btn-secondary" href="/staff/orders.html">Nhân viên</a>';
    }
    html += '<button class="btn btn-secondary" type="button" onclick="logout()">Đăng xuất</button>';
    container.innerHTML = html;
  } catch (error) {
    // Keep the default login button when the user is not authenticated.
  }
}

// Hiện số lượng trên menu "Giỏ hàng". Chưa đăng nhập thì để nguyên.
async function refreshCartBadge() {
  const link = document.querySelector('.site-nav a[href="checkout.html"]');
  if (!link) return;
  try {
    const response = await fetch('/client/api/cart', { credentials: 'same-origin' });
    if (!response.ok) {
      link.textContent = 'Giỏ hàng';
      return;
    }
    const data = await response.json();
    link.textContent = data.count > 0 ? 'Giỏ hàng (' + data.count + ')' : 'Giỏ hàng';
  } catch (error) {
    // Mất mạng: giữ nguyên nhãn hiện tại.
  }
}

// Nút "Mua ngay": thêm 1 ly vào giỏ hàng (session).
async function addToCart(productId, button) {
  try {
    const response = await fetch('/client/api/cart', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ product_id: productId, quantity: 1 })
    });
    if (response.status === 401) {
      window.location.href = 'login.html';
      return;
    }
    const data = await response.json();
    if (!data.ok) {
      alert(data.error || 'Không thêm được vào giỏ hàng');
      return;
    }
    refreshCartBadge();
    if (button) {
      const original = button.textContent;
      button.textContent = 'Đã thêm ✓';
      button.disabled = true;
      setTimeout(() => {
        button.textContent = original;
        button.disabled = false;
      }, 1200);
    }
  } catch (error) {
    alert('Không kết nối được backend. Hãy chạy python app.py.');
  }
}

document.addEventListener('DOMContentLoaded', function () {
  refreshAuthUI();
  refreshCartBadge();
});
