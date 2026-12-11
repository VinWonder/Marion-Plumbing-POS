// Cached reference data (one request per page load each).
import { api } from "./api.js";

const cache = new Map();
function once(key, loader) {
  if (!cache.has(key)) {
    cache.set(key, loader().catch((err) => { cache.delete(key); throw err; }));
  }
  return cache.get(key);
}

export const getCategories = () => once("categories", api.categories);
export const getBrands = () => once("brands", api.brands);
export const getBranches = () => once("branches", api.branches);
export const getHealth = () => once("health", api.health);
/** Counties that have at least one delivery sub-county, sorted by name. */
export const getLocations = () => once("locations", async () =>
  (await api.locations()).filter((c) => c.sub_counties.length > 0));

export async function topCategories() {
  const all = await getCategories();
  const counts = new Map();
  for (const c of all) {
    const top = c.parent_slug || c.slug;
    counts.set(top, (counts.get(top) || 0) + c.product_count);
  }
  return all.filter((c) => !c.parent_slug).map((c) => ({ ...c, total: counts.get(c.slug) || 0 }));
}

/** Every active product as a live card for one branch, keyed by SKU (the job planner builds lists from these). */
const catalogues = new Map();
export function getCatalogue(branchId) {
  if (!catalogues.has(branchId)) {
    catalogues.set(branchId, (async () => {
      const bySku = new Map();
      for (let page = 1; page <= 10; page += 1) {
        const res = await api.products({ page, page_size: 48, sort: "name", branch_id: branchId });
        res.items.forEach((p) => bySku.set(p.sku, p));
        if (page * 48 >= res.total) break;
      }
      return bySku;
    })().catch((err) => { catalogues.delete(branchId); throw err; }));
    setTimeout(() => catalogues.delete(branchId), 120000);     // prices and stock move: refetch after 2 minutes
  }
  return catalogues.get(branchId);
}
