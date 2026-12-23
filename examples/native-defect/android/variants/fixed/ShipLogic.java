// SPDX-License-Identifier: Apache-2.0
package com.example.bugclone.warehouse;

/** Fixed build (negative control): the shipped count equals the requested quantity. */
final class ShipLogic {
    private ShipLogic() {}

    static int shipped(int quantity) {
        return quantity;
    }
}
