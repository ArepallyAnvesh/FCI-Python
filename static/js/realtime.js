// ==========================================================
// realtime.js
// Socket.IO-driven UI shared by every page:
//   - live toasts, notification bell dropdown + badge
//   - live product card rendering (new listings)
//   - add-to-cart without a page reload (cart badge updates)
// The `socket` object is created once in base.html.
// ==========================================================

function esc(value) {
    const d = document.createElement('div');
    d.textContent = value == null ? '' : String(value);
    return d.innerHTML;
}

function showLiveToast(text, onClick) {
    const container = document.getElementById('liveToastContainer');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = 'live-toast';
    toast.textContent = text;
    if (onClick) toast.addEventListener('click', onClick);
    container.appendChild(toast);
    setTimeout(function () {
        toast.classList.add('fade-out');
        setTimeout(function () { toast.remove(); }, 300);
    }, 4500);
}

// Builds a product card element. Mirrors templates/_macros.html -> card().
function renderProductCard(p) {
    const img = p.image_path ? '/static/' + p.image_path : PLACEHOLDER_IMG;
    const price = Number(p.price).toFixed(2);
    const qty = Number(p.quantity);
    let ribbon = '';
    if (qty === 0) ribbon = '<span class="ribbon out">Out of stock</span>';
    else if (qty <= 10) ribbon = '<span class="ribbon low">Only ' + qty + ' left</span>';
    const action = qty > 0
        ? '<form method="post" action="/cart/add/' + p.product_id + '" class="js-add-cart">' +
          '<input type="hidden" name="next" value="' + esc(location.pathname + location.search) + '">' +
          '<button type="submit" class="btn-cart">Add to Cart</button></form>'
        : '<button type="button" class="btn-cart disabled" disabled>Sold out</button>';

    const el = document.createElement('div');
    el.className = 'pcard pcard-new';
    el.dataset.productId = p.product_id;
    el.innerHTML =
        '<a href="/product/' + p.product_id + '" class="pcard-img"><img src="' + esc(img) + '" alt="' + esc(p.product_name) + '">' + ribbon + '</a>' +
        '<div class="pcard-body">' +
        '<a href="/product/' + p.product_id + '" class="pcard-title">' + esc(p.product_name) + '</a>' +
        '<div class="pcard-sub">' + esc(p.category) + ' &middot; ' + esc(p.farmer_name) + '<span class="online-dot"></span></div>' +
        '<div class="pcard-price">&#8377;' + price + '<small> / unit</small></div>' + action + '</div>';
    return el;
}

function setCartBadge(count) {
    const badge = document.getElementById('cartBadge');
    if (!badge) return;
    badge.textContent = count;
    badge.style.display = count > 0 ? 'inline-block' : 'none';
}

document.addEventListener('DOMContentLoaded', function () {

    // ---------- Notification bell + dropdown ----------
    const badge = document.getElementById('notifBadge');
    const bell = document.getElementById('bellLink');
    const panel = document.getElementById('notifPanel');
    let unread = badge ? parseInt(badge.textContent || '0', 10) : 0;

    socket.on('new_notification', function (data) {
        unread += 1;
        if (badge) { badge.textContent = unread; badge.style.display = 'inline-block'; }
        showLiveToast('🔔 ' + data.title, function () { if (data.link) window.location.href = data.link; });
    });

    function renderNotifications(items) {
        if (!items.length) { panel.innerHTML = '<div class="np-empty">No notifications yet</div>'; return; }
        panel.innerHTML = items.map(function (n) {
            return '<a class="np-item ' + (n.is_read ? '' : 'unread') + '" href="' + esc(n.link || '#') + '">' +
                   '<b>' + esc(n.title) + '</b><span>' + esc(n.body || '') + '</span><small>' + esc(n.created_at) + '</small></a>';
        }).join('');
    }

    if (bell && panel) {
        bell.addEventListener('click', function (e) {
            e.stopPropagation();
            const opening = !panel.classList.contains('open');
            panel.classList.toggle('open');
            if (!opening) return;
            panel.innerHTML = '<div class="np-empty">Loading...</div>';
            fetch('/notifications/recent').then(r => r.json()).then(renderNotifications)
                .then(function () { return fetch('/notifications/mark-read', { method: 'POST' }); })
                .then(function () { unread = 0; if (badge) badge.style.display = 'none'; })
                .catch(function () { panel.innerHTML = '<div class="np-empty">Could not load notifications</div>'; });
        });
        panel.addEventListener('click', function (e) { e.stopPropagation(); });
        document.addEventListener('click', function () { panel.classList.remove('open'); });
    }

    // ---------- Account blocked / deleted by the admin -> sign out immediately ----------
    socket.on('account_blocked', function () {
        alert('Your account has been blocked or removed by the administrator.');
        window.location.href = '/logout';
    });

    // ---------- Presence dots ----------
    socket.on('presence_update', function (data) {
        document.querySelectorAll(
            '[data-presence-role="' + data.role + '"][data-presence-id="' + data.id + '"]'
        ).forEach(function (el) { el.classList.toggle('is-online', data.online); });
    });

    // ---------- Add to cart without reloading (product cards) ----------
    document.addEventListener('submit', function (e) {
        const form = e.target;
        if (!form.classList || !form.classList.contains('js-add-cart')) return;
        e.preventDefault();
        const btn = form.querySelector('button');
        const original = btn.textContent;
        btn.disabled = true;
        fetch(form.action, {
            method: 'POST', body: new FormData(form),
            headers: { 'X-Requested-With': 'fetch' }, credentials: 'same-origin'
        }).then(function (res) {
            if (res.redirected) { window.location.href = res.url; return null; }   // not logged in -> login page
            return res.json();
        }).then(function (data) {
            if (!data) return;
            if (data.ok) { setCartBadge(data.cart_count); btn.textContent = 'Added ✓'; showLiveToast('🛒 ' + data.message); }
            else { btn.textContent = original; showLiveToast('⚠️ ' + data.message); }
            setTimeout(function () { btn.textContent = original; btn.disabled = false; }, 1200);
        }).catch(function () { btn.textContent = original; btn.disabled = false; });
    });
});
