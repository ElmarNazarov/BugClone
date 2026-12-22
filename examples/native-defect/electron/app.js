// SPDX-License-Identifier: Apache-2.0
"use strict";

document.getElementById("ship").addEventListener("click", () => {
  const quantity = Number.parseInt(document.getElementById("qty").value.trim(), 10);
  const status = document.getElementById("status");
  status.textContent = Number.isInteger(quantity) ? `Shipped: ${globalThis.shipLogic.shipped(quantity)}` : "Invalid quantity";
});
