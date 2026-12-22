// SPDX-License-Identifier: Apache-2.0
package com.example.bugclone.warehouse;

import android.app.Activity;
import android.os.Bundle;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;

/** Synthetic warehouse screen: type a quantity, ship it, read the status line. */
public final class MainActivity extends Activity {
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        setContentView(R.layout.activity_main);
        final EditText qty = (EditText) findViewById(R.id.qty);
        final TextView status = (TextView) findViewById(R.id.status);
        Button ship = (Button) findViewById(R.id.ship);
        ship.setOnClickListener(v -> {
            int quantity;
            try {
                quantity = Integer.parseInt(qty.getText().toString().trim());
            } catch (NumberFormatException e) {
                status.setText("Invalid quantity");
                return;
            }
            status.setText("Shipped: " + ShipLogic.shipped(quantity));
        });
    }
}
