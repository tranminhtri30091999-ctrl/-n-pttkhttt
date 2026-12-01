let clientBannerTimer = null;

function escapeClientHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
  }[ch]));
}

function showClientBanner(message, isError = true) {
  const banner = document.getElementById('client-banner');
  if (!banner) {
    alert(message);
    return;
  }
  if (clientBannerTimer) {
    clearTimeout(clientBannerTimer);
  }
  banner.textContent = message;
  banner.className = 'status-banner ' + (isError ? 'is-error' : 'is-ok');
  banner.hidden = false;
  clientBannerTimer = setTimeout(() => {
    banner.hidden = true;
  }, 5000);
}

function redirectToLogin() {
  const currentPath = window.location.pathname + window.location.search;
  if (currentPath && currentPath.startsWith('/') && !currentPath.startsWith('//') && !currentPath.includes('\\')) {
    window.location.href = 'login.html?next=' + encodeURIComponent(currentPath);
    return;
  }
  window.location.href = 'login.html';
}

function updateCartBadge(count) {
  const link = document.querySelector('.site-nav a[href="checkout.html"]');
  if (!link) return;
  const total = Number(count) || 0;
  link.textContent = total > 0 ? 'Giỏ hàng (' + total + ')' : 'Giỏ hàng';
}

async function logout() {
  try {
    await fetch('/admin/logout', { method: 'POST', credentials: 'same-origin' });
  } finally {
    localStorage.removeItem('milkyLeafRole');
    window.location.href = 'login.html';
  }
}

// Gọi API JSON dùng chung: tự chuyển hướng khi chưa đăng nhập.
async function api(url, options) {
  const opts = Object.assign({
    credentials: 'same-origin'
  }, options || {});
  opts.headers = Object.assign(
    { 'Content-Type': 'application/json' },
    (options && options.headers) || {}
  );

  const response = await fetch(url, opts);
  if (response.status === 401) {
    localStorage.removeItem('milkyLeafRole');
    redirectToLogin();
    throw new Error('unauthorized');
  }

  let data = null;
  try {
    data = await response.json();
  } catch (e) {
    if (!response.ok) {
      throw new Error('Lỗi máy chủ (' + response.status + ')');
    }
    throw new Error('Phản hồi không hợp lệ từ máy chủ');
  }

  if (response.status === 403 && data && data.error === 'Tài khoản đã bị khóa') {
    localStorage.removeItem('milkyLeafRole');
    alert(data.error);
    window.location.href = 'login.html';
    throw new Error('unauthorized');
  }
  return data;
}

async function refreshAuthUI() {
  const container = document.querySelector('.auth-actions');
  if (!container) return;
  try {
    const response = await fetch('/admin/me', { credentials: 'same-origin' });
    if (!response.ok) {
      localStorage.removeItem('milkyLeafRole');
      return;
    }
    const data = await response.json();
    const user = data.user;
    let html = '<span class="user-name">' + escapeClientHtml(user.username) + '</span>';
    if (user.role === 'admin') {
      html += '<a class="btn btn-secondary" href="/admin/users.html">Admin</a>';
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
      updateCartBadge(0);
      return;
    }
    const data = await response.json();
    updateCartBadge(data.count);
  } catch (error) {
    // Mất mạng: giữ nguyên nhãn hiện tại.
  }
}

// Nút "Mua ngay" / "Thêm vào giỏ": thêm 1 ly vào giỏ hàng (session).
async function addToCart(productId, button) {
  const original = button
    ? (button.dataset.originalText || (button.dataset.originalText = button.textContent))
    : '';
  if (button) {
    if (button.dataset.resetTimer) {
      clearTimeout(Number(button.dataset.resetTimer));
      delete button.dataset.resetTimer;
    }
    button.disabled = true;
  }

  try {
    const response = await fetch('/client/api/cart', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ product_id: productId, quantity: 1 })
    });
    if (response.status === 401) {
      localStorage.removeItem('milkyLeafRole');
      redirectToLogin();
      return;
    }

    let data = {};
    try {
      data = await response.json();
    } catch (e) {
      data = { ok: false, error: 'Lỗi máy chủ (' + response.status + ')' };
    }

    if (response.status === 403 && data.error === 'Tài khoản đã bị khóa') {
      localStorage.removeItem('milkyLeafRole');
      showClientBanner(data.error, true);
      setTimeout(() => {
        window.location.href = 'login.html';
      }, 1200);
      return;
    }

    if (!response.ok || !data.ok) {
      if (button) {
        button.textContent = original;
        button.disabled = false;
      }
      showClientBanner(data.error || 'Không thêm được vào giỏ hàng', true);
      return;
    }

    updateCartBadge(data.count);
    if (button) {
      button.textContent = 'Đã thêm ✓';
      const timerId = setTimeout(() => {
        button.textContent = original;
        button.disabled = false;
        delete button.dataset.resetTimer;
      }, 1200);
      button.dataset.resetTimer = String(timerId);
    }
  } catch (error) {
    if (button) {
      button.textContent = original;
      button.disabled = false;
    }
    showClientBanner('Không kết nối được backend. Hãy chạy python app.py.', true);
  }
}

// Nút "Thêm vào giỏ" khai báo qua data-add-to-cart (không dùng inline onclick để
// trình soạn thảo không phải parse cú pháp Jinja {{ ... }} trong attribute).
document.addEventListener('click', function (event) {
  const target = event.target;
  const button = target && target.closest ? target.closest('[data-add-to-cart]') : null;
  if (!button) return;
  addToCart(Number(button.dataset.addToCart), button);
});

document.addEventListener('DOMContentLoaded', function () {
  refreshAuthUI();
  if (!document.getElementById('cart-list')) {
    refreshCartBadge();
  }
});
