// Shopping cart UI
const API = "/api";

export async function loadCart(userId) {
  const res = await fetch(`${API}/users/${userId}/cart`);
  if (!res.ok) throw new Error("failed to load cart");
  return res.json();
}

export function formatPrice(cents) {
  return (cents / 100).toLocaleString(undefined, { style: "currency", currency: "USD" });
}
