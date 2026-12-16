"use strict";

(() => {
  const byId = id => document.getElementById(id);
  const show = (id, value) => { byId(id).textContent = value; };
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const race = byId("run-race");

  function log(message, warning = false) {
    const row = document.createElement("li");
    const time = document.createElement("time");
    time.textContent = new Date().toLocaleTimeString("en-GB");
    row.append(time, message);
    if (warning) row.className = "warn";
    byId("race-log").append(row);
  }

  function showStock(stock) {
    show("on-hand", stock.stock_quantity);
    show("held", stock.reserved);
    show("available", stock.available);
  }

  async function workspace() {
    const id = runId();
    const tokens = await request("/api/v1/auth/register", {
      method: "POST", body: JSON.stringify({
        organization_name: "Race lab", organization_slug: "race-" + id,
        email: "race+" + id + "@demo.example.com", password: crypto.randomUUID(),
      }),
    });
    return apiFor(tokens);
  }

  function apiFor(tokens) {
    const auth = { Authorization: "Bearer " + tokens.access_token };
    const get = path => request("/api/v1" + path, { headers: auth });
    const post = (path, body, headers = {}) => request("/api/v1" + path, {
      method: "POST", headers: { ...headers, ...auth }, body: JSON.stringify(body),
    });
    const logout = () => post("/auth/logout", { refresh_token: tokens.refresh_token });
    return { get, post, logout };
  }

  const el = (tag, value = "", className = "") => {
    const node = document.createElement(tag);
    node.textContent = value;
    node.className = className;
    return node;
  };
  const when = time => new Date(time).toLocaleString("en-GB");
  let desk, page = 1, requestId = 0;
  const canManage = user => ["manager", "owner"].includes(user.role);

  function actionButton(label, fn) {
    const button = el("button", label);
    button.type = "button";
    button.onclick = async () => {
      button.disabled = true;
      show("desk-error", "");
      try { await fn(); } catch (e) { show("desk-error", e.message); }
      finally { button.disabled = false; }
    };
    return button;
  }

  function ticket(task, { api, user }) {
    const entry = el("article", "", "ticket");
    const header = el("div", "", "row");
    const stock = task.kind === "insufficient_stock";
    const assigned = task.assigned_to === user.id;
    const owner = assigned ? "you" : task.assigned_to?.slice(0, 8) || "unassigned";
    header.append(el("strong", stock ? "Insufficient stock" : "Fulfillment stalled"),
      el("b", task.severity.toUpperCase() + " · " + task.status, task.severity === "high" ? "priority" : ""));
    const { sku, requested, available, status, since } = task.details;
    const summary = stock ? sku + " · requested " + requested + ", available " + available
                          : status + " since " + when(since);
    entry.append(header, el("p", summary), el("p", "Order " + task.order_id + " · " + owner));
    const controls = el("div", "", "tools");
    const change = async (verb, body = {}) => {
      await api.post("/exceptions/" + task.id + "/" + verb, body);
      if (api === desk?.api) await loadQueue();
    };
    const open = task.status === "open";
    if (open) controls.append(actionButton("Claim", () => change("claim")));
    if (task.resolution) {
      entry.append(el("p", "Closing note: " + task.resolution));
    } else if (assigned || canManage(user)) {
      const note = el("input");
      note.placeholder = "Closing note (required)";
      note.setAttribute("aria-label", "Closing note");
      note.maxLength = 500;
      controls.append(note);
      const close = verb => {
        if (!note.value.trim()) { note.focus(); throw Error("Enter a short closing note first."); }
        return change(verb, { reason: note.value.trim() });
      };
      if (assigned) controls.append(actionButton("Resolve", () => close("resolve")));
      if (canManage(user)) controls.append(actionButton("Dismiss", () => close("dismiss")));
    }
    const history = el("ol");
    controls.append(actionButton("Order history", async () => {
      const events = await api.get("/orders/" + task.order_id + "/audit-logs?page_size=100");
      history.replaceChildren(...events.items.map(event => el("li",
        when(event.created_at) + " · " + event.action.replaceAll("_", " ") + " · " +
        (event.actor_id?.slice(0, 8) || "system") + (event.changes.reason ? ": " + event.changes.reason : "")
      )));
      if (events.total > events.items.length) history.append(el("li", "Showing the latest 100 events."));
    }));
    entry.append(controls, history);
    return entry;
  }

  async function loadQueue() {
    const revision = ++requestId;
    const current = desk;
    if (!current) return;
    const filter = byId("filter").value;
    const url = "/exceptions?page_size=5&page=" + page + (filter ? "&status=" + filter : "");
    const data = await current.api.get(url);
    if (revision !== requestId) return;
    if (!data.items.length && page > 1) { page = 1; return loadQueue(); }
    byId("prev-tasks").disabled = page === 1;
    byId("next-tasks").disabled = page >= data.pages;
    show("page-number", data.pages ? page + " / " + data.pages : "0 tasks");
    byId("tasks").replaceChildren(...data.items.map(task => ticket(task, current)));
    if (!data.items.length) show("tasks", "No exceptions in this view.");
  }

  let deliveryPage = 1, deliveryRevision = 0, polling;

  function deliveryCard(event, current) {
    const card = el("article", "", "ticket");
    const header = el("div", "", "row");
    header.append(el("strong", "Order " + event.order_id.slice(0, 8) + " · " + event.event_type),
      el("b", event.status.toUpperCase(), event.status === "failed" ? "priority" : ""));
    card.append(header, el("p", "Event " + event.id + " · " + event.replay_count + " of 2 replays used"));
    if (event.next_attempt_at) card.append(el("p", "Next attempt: " + when(event.next_attempt_at)));
    if (event.last_error) card.append(el("p", "Last error: " + event.last_error));
    if (event.attempts.length) {
      const history = el("ol");
      for (const attempt of event.attempts) {
        history.append(el("li", when(attempt.created_at) + " · " +
          (attempt.error || "Accepted · HTTP " + attempt.status_code)));
      }
      card.append(history);
    }
    if (event.status === "failed" && event.replay_count < 2) {
      const controls = el("div", "", "tools");
      controls.append(actionButton("Replay notification", async () => {
        await current.api.post("/deliveries/" + event.id + "/replay", { replay_count: event.replay_count });
        if (current === desk) await refreshDeliveries();
      }));
      card.append(controls);
    }
    return card;
  }

  function clearDeliveries() {
    clearTimeout(polling);
    deliveryRevision++;
    deliveryPage = 1;
    byId("delivery-filter").value = "";
    byId("delivery-list").replaceChildren();
    byId("notifications").hidden = true;
    show("delivery-error", "");
  }

  async function refreshDeliveries(remaining = 30) {
    clearTimeout(polling);
    const revision = ++deliveryRevision;
    const current = desk;
    if (!current || !canManage(current.user)) return;
    const filter = byId("delivery-filter").value;
    const path = "/deliveries?page_size=5&page=" + deliveryPage + (filter ? "&status=" + filter : "");
    try {
      const data = await current.api.get(path);
      if (revision !== deliveryRevision) return;
      if (!data.items.length && deliveryPage > 1) { deliveryPage = 1; return refreshDeliveries(); }
      byId("delivery-prev").disabled = deliveryPage === 1;
      byId("delivery-next").disabled = deliveryPage >= data.pages;
      show("delivery-page", data.pages ? deliveryPage + " / " + data.pages : "0 events");
      byId("delivery-list").replaceChildren(...data.items.map(event => deliveryCard(event, current)));
      if (!data.items.length) show("delivery-list", "No notifications in this view.");
      show("delivery-error", "");
      if (remaining > 0 && data.items.some(event => event.status === "pending")) {
        polling = setTimeout(() => refreshDeliveries(remaining - 1), 1100);
      }
    } catch (e) {
      if (revision === deliveryRevision) show("delivery-error", e.message);
    }
  }

  byId("delivery-filter").onchange = () => { deliveryPage = 1; refreshDeliveries(); };
  byId("delivery-refresh").onclick = () => refreshDeliveries();
  byId("delivery-next").onclick = () => { deliveryPage++; refreshDeliveries(); };
  byId("delivery-prev").onclick = () => { deliveryPage = Math.max(1, deliveryPage - 1); refreshDeliveries(); };

  async function connect(api, label, isDemo) {
    const user = await api.get("/auth/me");
    if (user.role === "viewer") throw Error("A staff, manager or owner account is required.");
    if (isDemo && desk && !desk.isDemo) return;
    clearDeliveries();
    desk = { api, user, isDemo };
    if (canManage(user)) {
      byId("notifications").hidden = false;
      refreshDeliveries();
    }
    page = 1;
    byId("filter").value = "";
    byId("tasks").replaceChildren();
    byId("queue-panel").hidden = false;
    byId("staff-login").open = false;
    byId("staff-login").hidden = !isDemo;
    byId("sign-out").hidden = isDemo;
    show("workspace-name", label + " · " + user.role);
    show("desk-error", "");
    await loadQueue();
  }

  function report(e) { show("desk-error", e.message); }

  byId("filter").onchange = () => { page = 1; loadQueue().catch(report); };
  byId("refresh-tasks").onclick = () => loadQueue().catch(report);
  byId("next-tasks").onclick = () => { page++; loadQueue().catch(report); };
  byId("prev-tasks").onclick = () => { page = Math.max(1, page - 1); loadQueue().catch(report); };
  byId("login-form").onsubmit = async event => {
    event.preventDefault();
    if (!window.isSecureContext && !["localhost", "127.0.0.1"].includes(location.hostname)) {
      return report(Error("Use HTTPS or localhost to sign in."));
    }
    const form = event.currentTarget;
    const payload = Object.fromEntries(new FormData(form));
    form.elements.password.value = "";
    try {
      const tokens = await request("/api/v1/auth/login", { method: "POST", body: JSON.stringify(payload) });
      await connect(apiFor(tokens), payload.organization_slug, false);
      form.reset();
    } catch (e) { report(e); }
  };
  byId("sign-out").onclick = async () => {
    const session = desk;
    desk = null;
    clearDeliveries();
    requestId++;
    byId("queue-panel").hidden = true;
    byId("staff-login").hidden = false;
    byId("sign-out").hidden = true;
    byId("tasks").replaceChildren();
    show("workspace-name", "Signed out");
    show("desk-error", "");
    await session.api.logout().catch(report);
  };

  async function runRace() {
    race.disabled = true;
    race.textContent = "Running race…";
    byId("race-log").replaceChildren();
    ["on-hand", "held", "available", "timer", "buyer-A", "buyer-B"].forEach(id => show(id, "—"));
    show("race-error", "");
    try {
      const api = await workspace();
      const product = await api.post("/products", {
        sku: "LAST-UNIT", name: "Studio headphones", unit_price_cents: 9500, stock_quantity: 1,
      });
      const stock = () => api.get("/products/" + product.id + "/availability");
      showStock(await stock());
      const buyers = await Promise.all(["A", "B"].map(async name => {
        const customer = await api.post("/customers", { name: "Buyer " + name });
        const order = await api.post("/orders", {
          customer_id: customer.id, currency: "CHF", items: [{ product_id: product.id, quantity: 1 }],
        }, { "Idempotency-Key": crypto.randomUUID() });
        show("buyer-" + name, "Draft");
        return { name, order, path: "/orders/" + order.id };
      }));
      log("Two drafts created. Both request the final unit.");
      const results = await Promise.allSettled(buyers.map(buyer =>
        api.post(buyer.path + "/reserve", { version: buyer.order.version, ttl_seconds: 8 })
      ));
      const index = results.findIndex(result => result.status === "fulfilled");
      const failed = results[1 - index];
      if (index < 0 || failed?.reason?.code !== "INSUFFICIENT_STOCK" || failed.reason.status !== 409) {
        throw new Error("Unexpected reservation result. Compare the order and stock records.");
      }
      const winner = buyers[index], waiting = buyers[1 - index];
      const deadline = Date.parse(results[index].value.reservation_expires_at);
      show("buyer-" + winner.name, "Draft · reserved");
      show("buyer-" + waiting.name, "Draft · waiting");
      log("Buyer " + winner.name + " holds the unit.");
      log("Buyer " + waiting.name + " blocked · HTTP 409", true);
      await connect(api, "Demo workspace · last unit", true).catch(report);
      // Only the database can release stock. Never use the browser's clock as authority.
      for (let poll = 0; ; poll++) {
        const current = await stock();
        showStock(current);
        show("timer", Math.max(0, Math.ceil((deadline - Date.parse(current.as_of)) / 1000)) + "s");
        if (current.available === 1 && current.reserved === 0) break;
        if (poll === 30) throw new Error("Availability did not recover before the timeout.");
        await pause(500);
      }
      show("buyer-" + winner.name, "Draft · expired");
      log("Hold expired. One unit available again.");
      await pause(850);
      const confirmed = await api.post(waiting.path + "/confirm", { version: waiting.order.version });
      const remaining = await stock();
      showStock(remaining);
      if (confirmed.status !== "confirmed" || remaining.stock_quantity !== 0 || remaining.reserved !== 0) {
        throw new Error("The final inventory check failed.");
      }
      show("buyer-" + waiting.name, "Confirmed");
      log("Buyer " + waiting.name + " confirmed. Exactly one unit sold.");
      if (desk?.api === api) await refreshDeliveries();
    } catch (e) {
      show("race-error", e.message);
    } finally {
      race.disabled = false;
      race.textContent = "Run race again";
    }
  }
  race.addEventListener("click", runRace);
})();
