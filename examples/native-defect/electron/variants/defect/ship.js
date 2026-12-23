// SPDX-License-Identifier: Apache-2.0
// Known synthetic defect (stage 22 gate): the shipped count is off by one.
"use strict";

globalThis.shipLogic = { shipped: (quantity) => quantity - 1 };
