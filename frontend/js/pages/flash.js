// Flash sales (#/flash): every running sale at the shopper's branch, soonest-ending first, with live countdowns.
// Sales are real (set by staff in the back office, capped and enforced at checkout), so there are no fake timers.
import { api } from "../api.js";
import { reveal, splitCountdown, startCountdowns } from "../fx.js";
import { state } from "../state.js";
import { errorMessage, html, mount, productCard, remember, skeletons } from "../ui.js";

export async function render(page) {
  document.title = "Flash sales · Marion Plumbing";
  mount(page, html`<div class="container-xl">
    <section class="flash-hero"><div><span class="eyebrow light"><i class="bi bi-lightning-charge-fill"></i> Flash sales</span>
      <h1>Big savings, for a short time</h1><p>Limited units at the price shown. When the timer ends or the units run out, prices go back to normal.</p></div>
      <div id="flashTimer"></div></section>
    <div class="grid-products" id="flashGrid">${skeletons(8)}</div></div>`);
  const load = async () => {
    try {
      const res = await api.flashSales(state.branchId, 48);
      remember(res.items);
      mount("#flashTimer", res.ends_at ? splitCountdown(res.ends_at, "Next one ends in") : "");
      if (res.items.length) {
        mount("#flashGrid", res.items.map(productCard));
      } else {
        mount("#flashGrid", html`<div class="empty grid-empty"><i class="bi bi-lightning"></i>
          <h2 class="h5 mt-3">No flash sales running at ${state.branch?.name.split(" - ")[0] || "your branch"} right now</h2>
          ${res.next_starts_at ? html`<p class="muted">The next one starts in ${splitCountdown(res.next_starts_at, "")}</p>` : html`<p class="muted">Check back soon, or browse today's best prices.</p>`}
          <a class="btn-pill-outline mt-2" href="#/products">Shop all products</a></div>`);
      }
      startCountdowns();
      reveal(page);
    } catch (err) {
      mount("#flashGrid", html`<div class="empty grid-empty"><i class="bi bi-wifi-off"></i><p class="mt-3">${errorMessage(err)}</p></div>`);
    }
  };
  // A sale ending (or the next one starting) reloads the list so prices are never stale.
  page.addEventListener("countdown:end", () => setTimeout(load, 1500));
  await load();
}
