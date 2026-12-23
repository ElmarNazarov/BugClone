// SPDX-License-Identifier: Apache-2.0
// Synthetic iOS gate app (Master stage 22, FP-19): a cart of synthetic items with a 10% discount.
// The default build carries a planted defect; building with BUGCLONE_FIXED in
// SWIFT_ACTIVE_COMPILATION_CONDITIONS gives the fixed build used as the negative control.
import SwiftUI

@main
struct BugCloneCartApp: App {
    var body: some Scene {
        WindowGroup { CartView() }
    }
}

struct CartLine {
    let name: String
    let cents: Int
    let quantity: Int
}

enum Pricing {
    /// Synthetic cart: 2 x 40.00 + 2 x 10.00 = 100.00.
    static let lines = [
        CartLine(name: "Notebook", cents: 4000, quantity: 2),
        CartLine(name: "Pen", cents: 1000, quantity: 2),
    ]

    static func subtotal(_ lines: [CartLine]) -> Int {
        lines.reduce(0) { $0 + $1.cents * $1.quantity }
    }

    /// The discounted total: one discount of `percent` on the subtotal.
    static func total(subtotalCents: Int, percent: Int) -> Int {
        let once = subtotalCents - subtotalCents * percent / 100
        #if BUGCLONE_FIXED
        return once
        #else
        // Planted defect: the discount is applied a second time to the already discounted amount.
        return once - once * percent / 100
        #endif
    }

    static func format(_ cents: Int) -> String {
        String(format: "%d.%02d", cents / 100, cents % 100)
    }
}

struct CartView: View {
    @State private var discountApplied = false

    var body: some View {
        let subtotal = Pricing.subtotal(Pricing.lines)
        let total = discountApplied ? Pricing.total(subtotalCents: subtotal, percent: 10) : subtotal
        VStack(spacing: 16) {
            ForEach(Pricing.lines, id: \.name) { line in
                Text("\(line.quantity) x \(line.name) \(Pricing.format(line.cents))")
            }
            Text(Pricing.format(subtotal)).accessibilityIdentifier("cart.subtotal")
            Button {
                discountApplied = true
            } label: {
                Text(verbatim: "Apply 10% discount")
            }
            .accessibilityIdentifier("cart.applyDiscount")
            // The value says whether the discount is in the shown total, so the UI test never reads a total that
            // was rendered before the tap took effect.
            Text(Pricing.format(total))
                .accessibilityIdentifier("cart.total")
                .accessibilityValue(discountApplied ? "discounted" : "subtotal")
        }
        .padding()
    }
}
