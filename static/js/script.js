// ==========================================================
// script.js
// Non-realtime UI: hero carousel, search suggestions, image preview
// on add/edit product, delete confirmation, simple validation.
// ==========================================================

document.addEventListener('DOMContentLoaded', function () {

    // ---------- Hero carousel (home page) ----------
    const carousel = document.getElementById('carousel');
    if (carousel) {
        const slides = carousel.querySelectorAll('.slide');
        const dots = document.getElementById('carDots');
        let current = 0, timer;

        slides.forEach(function (_, i) {
            const d = document.createElement('button');
            d.setAttribute('aria-label', 'Go to slide ' + (i + 1));
            d.addEventListener('click', function () { show(i); restart(); });
            dots.appendChild(d);
        });

        function show(i) {
            current = (i + slides.length) % slides.length;
            slides.forEach(function (s, idx) { s.classList.toggle('active', idx === current); });
            dots.querySelectorAll('button').forEach(function (d, idx) { d.classList.toggle('on', idx === current); });
        }
        function restart() { clearInterval(timer); timer = setInterval(function () { show(current + 1); }, 5000); }

        document.getElementById('carPrev').addEventListener('click', function () { show(current - 1); restart(); });
        document.getElementById('carNext').addEventListener('click', function () { show(current + 1); restart(); });
        show(0); restart();
    }

    // ---------- Search suggestions ----------
    const input = document.getElementById('searchInput');
    const box = document.getElementById('suggestBox');
    if (input && box) {
        let debounce;
        input.addEventListener('input', function () {
            clearTimeout(debounce);
            const q = input.value.trim();
            if (!q) { box.classList.remove('open'); return; }
            debounce = setTimeout(function () {
                fetch('/api/suggest?q=' + encodeURIComponent(q)).then(r => r.json()).then(function (items) {
                    if (!items.length) { box.classList.remove('open'); return; }
                    box.innerHTML = '';
                    items.forEach(function (it) {
                        const a = document.createElement('a');
                        a.href = it.type === 'category'
                            ? '/products?category=' + encodeURIComponent(it.label)
                            : '/products?keyword=' + encodeURIComponent(it.label);
                        a.innerHTML = '<span>' + (it.type === 'category' ? '&#9776;' : '&#128269;') + '</span>';
                        const label = document.createElement('b');
                        label.textContent = it.label;
                        a.appendChild(label);
                        if (it.type === 'category') {
                            const tag = document.createElement('small');
                            tag.textContent = 'in category';
                            a.appendChild(tag);
                        }
                        box.appendChild(a);
                    });
                    box.classList.add('open');
                }).catch(function () {});
            }, 150);
        });
        document.addEventListener('click', function (e) { if (!e.target.closest('.search-box')) box.classList.remove('open'); });
    }

    // ---------- Image preview for Add/Edit Product forms ----------
    const imageInput = document.getElementById('productImage');
    const imagePreview = document.getElementById('imagePreview');
    if (imageInput && imagePreview) {
        imageInput.addEventListener('change', function () {
            const file = imageInput.files[0];
            if (file) {
                const reader = new FileReader();
                reader.onload = function (e) { imagePreview.src = e.target.result; imagePreview.style.display = 'block'; };
                reader.readAsDataURL(file);
            }
        });
    }

    // ---------- Delete confirmation ----------
    document.querySelectorAll('.confirm-delete-form').forEach(function (form) {
        form.addEventListener('submit', function (e) {
            if (!confirm('Are you sure you want to delete this product? This cannot be undone.')) e.preventDefault();
        });
    });

    // ---------- Password length check on register ----------
    const regForm = document.getElementById('registerForm');
    if (regForm) {
        regForm.addEventListener('submit', function (e) {
            const password = regForm.querySelector('[name="password"]');
            if (password && password.value.length < 4) {
                e.preventDefault();
                alert('Password must be at least 4 characters long.');
            }
        });
    }
});
