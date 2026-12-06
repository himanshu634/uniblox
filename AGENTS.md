# Repository Guidelines

## Project Structure

This checkout contains the specification for an ecommerce checkout and rewards service. Start with `assignment.md` for business rules and deliverables, then read `CLAUDE.md` for implementation priorities. The stack, source layout, test directories, and assets are still open. When adding the service, identify its entry point, tests, and product seed data in the README. Seed at least five products, including one with limited stock.

## Build, Test, and Development Commands

Build and test commands become available with the first implementation. Document the exact commands to install dependencies, seed inventory, start the API, build it if needed, and run both the full suite and one test. Add the commands and a short architecture overview to `CLAUDE.md`. Verify the instructions from a clean checkout using only public dependencies and local configuration.

## Coding Style and Naming

Once a language is selected, follow its standard indentation and naming conventions and document any formatter or linter command. Use the brief’s domain terms consistently across code, API examples, and tests. Distinguish coupon generation from redemption and gross revenue from net revenue. Use integer minor units or exact decimal arithmetic for money and record the discount rounding rule in `DECISIONS.md`.

## Testing Guidelines

Choose a framework with the stack. The assignment sets no numeric coverage target. Name tests for observable outcomes, such as `checkout_retry_preserves_stock`. Include at least one test with repeated or competing operations. For example, have two carts compete for the last unit and assert that exactly one order succeeds and stock ends at zero. Also check that failed checkout leaves its coupon available and that repeated admin reports reconcile with recorded orders.

## Commits and Pull Requests

The brief calls for meaningful incremental commits. This checkout has no Git history to establish a message format. Use a focused subject such as `Prevent duplicate coupon redemption`. In a pull request, describe the behavior changed, the invariant affected, and the test that demonstrates it. Record material decisions, alternatives, and trade-offs in `DECISIONS.md` as you work.
