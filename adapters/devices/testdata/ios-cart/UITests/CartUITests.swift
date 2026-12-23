// SPDX-License-Identifier: Apache-2.0
// XCUITest driver of the synthetic gate app. It only drives the UI and reports what it reads as
// BUGCLONE_OBSERVATION lines; it asserts nothing about the total. The verdict comes from the BugClone
// oracle and verification gate, not from this test.
import XCTest

final class CartUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    private func report(_ key: String, _ value: String) {
        let line = "BUGCLONE_OBSERVATION \(key)=\(value)"
        print(line)
        XCTContext.runActivity(named: line) { _ in }
    }

    func testTotalAfterDiscount() {
        let app = XCUIApplication()
        app.launch()
        let subtotal = app.staticTexts["cart.subtotal"]
        XCTAssertTrue(subtotal.waitForExistence(timeout: 60), "the cart did not render")
        report("cartSubtotal", subtotal.label)
        let apply = app.buttons["cart.applyDiscount"]
        XCTAssertTrue(apply.waitForExistence(timeout: 10), "the discount button is missing")
        let total = app.staticTexts["cart.total"]
        XCTAssertTrue(total.waitForExistence(timeout: 10), "the total is missing")
        // Read the total only once it includes the discount: right after the tap the old (undiscounted) total can
        // still be on screen. A tap that did not land is repeated once (applying the discount is idempotent).
        let discounted = NSPredicate(format: "value == %@", "discounted")
        apply.tap()
        if XCTWaiter.wait(for: [expectation(for: discounted, evaluatedWith: total)], timeout: 15) != .completed {
            apply.tap()
            let applied = XCTWaiter.wait(for: [expectation(for: discounted, evaluatedWith: total)], timeout: 30)
            XCTAssertEqual(applied, .completed, "the discount was not applied to the total")
        }
        report("cartTotal", total.label)
    }
}
