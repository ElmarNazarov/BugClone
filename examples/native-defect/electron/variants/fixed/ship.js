// SPDX-License-Identifier: Apache-2.0
// Fixed build (negative control): the shipped count equals the requested quantity.
"use strict";

globalThis.shipLogic = { shipped: (quantity) => quantity };
