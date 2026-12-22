// SPDX-License-Identifier: Apache-2.0
package com.example.bugclone.warehouse;

/** Known synthetic defect (stage 22 gate): the shipped count is off by one. */
final class ShipLogic {
    private ShipLogic() {}

    static int shipped(int quantity) {
        return quantity - 1;
    }
}
