const API_BASE = window.location.origin;
const TOKEN_KEY = "vsb_token";

function getToken() {
  return localStorage.getItem(TOKEN_KEY) || "";
}

function setToken(token) {
  localStorage.setItem(TOKEN_KEY, token);
}

function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

function showToast(message, isError = false) {
  const toast = document.getElementById("toast");
  if (!toast) {
    return;
  }
  toast.textContent = message;
  toast.style.background = isError ? "#8f3127" : "#221a16";
  toast.classList.remove("hidden");
  window.clearTimeout(showToast.timeoutId);
  showToast.timeoutId = window.setTimeout(() => toast.classList.add("hidden"), 3200);
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  const token = getToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  const response = await fetch(`${API_BASE}${path}`, { ...options, headers });
  const payload = await response.json().catch(() => ({ success: false, error: "Invalid server response" }));
  if (!response.ok) {
    throw new Error(payload.error || "Request failed");
  }
  return payload;
}

function formatCurrency(value) {
  return new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format(Number(value || 0));
}

function formatDate(value) {
  return new Date(value).toLocaleString("en-IN", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function parseQuery() {
  return new URLSearchParams(window.location.search);
}

async function initDashboardPage() {
  const loginView = document.getElementById("loginView");
  const dashboardView = document.getElementById("dashboardView");
  const loginForm = document.getElementById("loginForm");
  const shopForm = document.getElementById("shopForm");
  const productForm = document.getElementById("productForm");
  const logoutButton = document.getElementById("logoutButton");

  let currentShop = null;
  let currentUser = null;

  async function loadDashboard() {
    const me = await api("/api/me");
    currentUser = me.user;
    currentShop = me.shop;

    document.getElementById("welcomeMessage").textContent = `Welcome back, ${currentUser.name}`;
    document.getElementById("heroStoreLink").href = `/store.html?shop_id=${currentShop.id}`;

    shopForm.name.value = currentShop.name;
    shopForm.category.value = currentShop.category;
    shopForm.theme_color.value = currentShop.theme_color;
    shopForm.description.value = currentShop.description || "";

    const productsResponse = await api(`/api/products/${currentShop.id}`);
    const ordersResponse = await api(`/api/orders/${currentShop.id}`);

    renderDashboardMetrics(productsResponse.products, ordersResponse.orders);
    renderProducts(productsResponse.products);
    renderOrders(ordersResponse.orders);

    loginView.classList.add("hidden");
    dashboardView.classList.remove("hidden");
  }

  function renderDashboardMetrics(products, orders) {
    const paidOrders = orders.filter((order) => order.payment_status === "paid").length;
    document.getElementById("heroProductCount").textContent = products.length;
    document.getElementById("heroOrderCount").textContent = orders.length;
    document.getElementById("productCount").textContent = products.length;
    document.getElementById("orderCount").textContent = orders.length;
    document.getElementById("paidOrderCount").textContent = paidOrders;
  }

  function renderProducts(products) {
    const container = document.getElementById("productList");
    if (!products.length) {
      container.className = "grid-list empty-state";
      container.textContent = "No products yet.";
      return;
    }

    container.className = "grid-list";
    container.innerHTML = products
      .map(
        (product) => `
          <article class="product-row">
            <div>
              <strong>${product.name}</strong>
              <small>${product.description || "No description added yet."}</small>
            </div>
            <div>
              <strong>${formatCurrency(product.price)}</strong>
              <small>${formatDate(product.created_at)}</small>
            </div>
          </article>
        `
      )
      .join("");
  }

  function renderOrders(orders) {
    const container = document.getElementById("orderList");
    if (!orders.length) {
      container.className = "order-list empty-state";
      container.textContent = "Orders will appear here after storefront checkout.";
      return;
    }

    container.className = "order-list";
    container.innerHTML = orders
      .map((order) => {
        const items = order.items.map((item) => `${item.name} x${item.quantity}`).join(", ");
        const statusClass = order.payment_status === "paid" ? "paid" : "pending";
        return `
          <article class="order-row">
            <div>
              <strong>${order.id}</strong>
              <small>${order.customer_name} · ${order.customer_email} · ${order.customer_phone}</small>
              <small>${items}</small>
            </div>
            <div>
              <div class="status-pill ${statusClass}">${order.status} / ${order.payment_status}</div>
              <small>${formatCurrency(order.total_amount)} · ${formatDate(order.created_at)}</small>
            </div>
          </article>
        `;
      })
      .join("");
  }

  loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const formData = new FormData(loginForm);
    try {
      const response = await api("/api/login", {
        method: "POST",
        body: JSON.stringify({
          email: formData.get("email"),
          password: formData.get("password"),
        }),
      });
      setToken(response.token);
      showToast("Login successful");
      await loadDashboard();
    } catch (error) {
      showToast(error.message, true);
    }
  });

  shopForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const formData = new FormData(shopForm);
    try {
      const response = await api("/api/shop", {
        method: "PUT",
        body: JSON.stringify({
          name: formData.get("name"),
          category: formData.get("category"),
          theme_color: formData.get("theme_color"),
          description: formData.get("description"),
        }),
      });
      currentShop = response.shop;
      document.getElementById("heroStoreLink").href = `/store.html?shop_id=${currentShop.id}`;
      showToast("Shop details updated");
      await loadDashboard();
    } catch (error) {
      showToast(error.message, true);
    }
  });

  productForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const formData = new FormData(productForm);
    try {
      await api("/api/products", {
        method: "POST",
        body: JSON.stringify({
          name: formData.get("name"),
          price: formData.get("price"),
          description: formData.get("description"),
        }),
      });
      productForm.reset();
      showToast("Product added");
      await loadDashboard();
    } catch (error) {
      showToast(error.message, true);
    }
  });

  logoutButton.addEventListener("click", () => {
    clearToken();
    dashboardView.classList.add("hidden");
    loginView.classList.remove("hidden");
    showToast("Logged out");
  });

  if (getToken()) {
    try {
      await loadDashboard();
    } catch (error) {
      clearToken();
      showToast(error.message, true);
    }
  }
}

async function initMarketplacePage() {
  try {
    const response = await api("/api/shops");
    const container = document.getElementById("marketplaceGrid");
    if (!response.shops.length) {
      container.className = "market-grid empty-state";
      container.textContent = "No shops found.";
      return;
    }

    container.className = "market-grid";
    container.innerHTML = response.shops
      .map(
        (shop) => `
          <article class="market-card">
            <div class="shop-row">
              <div>
                <span class="eyebrow">${shop.category}</span>
                <h3>${shop.name}</h3>
              </div>
              <div class="store-pill" style="background:${shop.theme_color}; color:#fff;">${shop.product_count} products</div>
            </div>
            <p>${shop.description || "No description yet."}</p>
            <div class="meta-row">
              ${(shop.preview_products || [])
                .map((product) => `<span>${product.name} · ${formatCurrency(product.price)}</span>`)
                .join("") || "<span>No products yet</span>"}
            </div>
            <a class="btn btn-primary" href="/store.html?shop_id=${shop.id}">Visit store</a>
          </article>
        `
      )
      .join("");
  } catch (error) {
    showToast(error.message, true);
  }
}

async function initStorePage() {
  const query = parseQuery();
  const shopId = query.get("shop_id");
  const productGrid = document.getElementById("storeProductGrid");
  const cartItems = document.getElementById("cartItems");
  const checkoutForm = document.getElementById("checkoutForm");

  if (!shopId) {
    productGrid.textContent = "Missing shop_id query parameter.";
    return;
  }

  let shop = null;
  let products = [];
  let cart = [];

  function updateCartUi() {
    const total = cart.reduce((sum, item) => sum + item.price * item.quantity, 0);
    document.getElementById("cartTotal").textContent = formatCurrency(total);
    if (!cart.length) {
      cartItems.className = "stack gap-sm empty-state";
      cartItems.textContent = "Add a product to get started.";
      return;
    }

    cartItems.className = "stack gap-sm";
    cartItems.innerHTML = cart
      .map(
        (item) => `
          <article class="cart-row">
            <div>
              <strong>${item.name}</strong>
              <small>${formatCurrency(item.price)} each</small>
            </div>
            <div>
              <small>Qty ${item.quantity}</small>
              <button class="btn btn-soft" type="button" data-remove="${item.product_id}">Remove</button>
            </div>
          </article>
        `
      )
      .join("");

    cartItems.querySelectorAll("[data-remove]").forEach((button) => {
      button.addEventListener("click", () => {
        cart = cart.filter((item) => item.product_id !== button.dataset.remove);
        updateCartUi();
      });
    });
  }

  function addToCart(product) {
    const existing = cart.find((item) => item.product_id === product.id);
    if (existing) {
      existing.quantity += 1;
    } else {
      cart.push({
        product_id: product.id,
        name: product.name,
        price: Number(product.price),
        quantity: 1,
      });
    }
    updateCartUi();
    showToast(`${product.name} added to cart`);
  }

  function renderProducts() {
    if (!products.length) {
      productGrid.className = "product-grid empty-state";
      productGrid.textContent = "This shop does not have products yet.";
      return;
    }

    productGrid.className = "product-grid";
    productGrid.innerHTML = products
      .map(
        (product) => `
          <article class="store-card">
            <span class="eyebrow">${shop.category}</span>
            <h3>${product.name}</h3>
            <p>${product.description || "No description yet."}</p>
            <div class="price">${formatCurrency(product.price)}</div>
            <button class="btn btn-primary" type="button" data-product="${product.id}">Add to cart</button>
          </article>
        `
      )
      .join("");

    productGrid.querySelectorAll("[data-product]").forEach((button) => {
      button.addEventListener("click", () => {
        const product = products.find((item) => item.id === button.dataset.product);
        if (product) {
          addToCart(product);
        }
      });
    });
  }

  async function loadStore() {
    const response = await api(`/api/products/${shopId}`);
    shop = response.shop;
    products = response.products;
    document.title = `${shop.name} Storefront`;
    document.getElementById("storeName").textContent = shop.name;
    document.getElementById("storeDescription").textContent = shop.description || "Shop the latest products below.";
    document.getElementById("storeCategory").textContent = shop.category;
    document.getElementById("storeHero").style.background = `linear-gradient(135deg, ${shop.theme_color}, #3b241a)`;
    renderProducts();
  }

  async function openRazorpay(order) {
    const paymentOrder = await api("/api/create-payment-order", {
      method: "POST",
      body: JSON.stringify({ order_id: order.id }),
    });

    if (paymentOrder.mock_mode) {
      await api("/api/verify-payment", {
        method: "POST",
        body: JSON.stringify({
          order_id: order.id,
          razorpay_order_id: paymentOrder.razorpay_order_id,
          razorpay_payment_id: `pay_mock_${crypto.randomUUID().replace(/-/g, "").slice(0, 14)}`,
          razorpay_signature: `mock_${Date.now()}`,
        }),
      });
      showToast("Mock Razorpay payment completed");
      return;
    }

    await new Promise((resolve, reject) => {
      const razorpay = new window.Razorpay({
        key: paymentOrder.key_id,
        amount: paymentOrder.amount,
        currency: paymentOrder.currency,
        name: shop.name,
        description: `Order ${order.id}`,
        order_id: paymentOrder.razorpay_order_id,
        handler: async (response) => {
          try {
            await api("/api/verify-payment", {
              method: "POST",
              body: JSON.stringify({
                order_id: order.id,
                razorpay_order_id: response.razorpay_order_id,
                razorpay_payment_id: response.razorpay_payment_id,
                razorpay_signature: response.razorpay_signature,
              }),
            });
            resolve();
          } catch (error) {
            reject(error);
          }
        },
        prefill: {
          name: checkoutForm.customer_name.value,
          email: checkoutForm.customer_email.value,
          contact: checkoutForm.customer_phone.value,
        },
        theme: { color: shop.theme_color },
      });
      razorpay.on("payment.failed", (event) => reject(new Error(event.error.description || "Payment failed")));
      razorpay.open();
    });
    showToast("Payment verified successfully");
  }

  checkoutForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!cart.length) {
      showToast("Add at least one product before checkout", true);
      return;
    }

    const formData = new FormData(checkoutForm);
    try {
      const response = await api("/api/order", {
        method: "POST",
        body: JSON.stringify({
          shop_id: shopId,
          customer_name: formData.get("customer_name"),
          customer_email: formData.get("customer_email"),
          customer_phone: formData.get("customer_phone"),
          payment_method: formData.get("payment_method"),
          items: cart.map((item) => ({ product_id: item.product_id, quantity: item.quantity })),
        }),
      });

      if (response.order.payment_method === "razorpay") {
        await openRazorpay(response.order);
      } else {
        showToast("Cash on delivery order placed");
      }

      cart = [];
      updateCartUi();
      checkoutForm.reset();
      await loadStore();
    } catch (error) {
      showToast(error.message, true);
    }
  });

  await loadStore();
  updateCartUi();
}

document.addEventListener("DOMContentLoaded", () => {
  const page = document.body.dataset.page;
  if (page === "dashboard") {
    initDashboardPage();
  }
  if (page === "marketplace") {
    initMarketplacePage();
  }
  if (page === "store") {
    initStorePage();
  }
});
