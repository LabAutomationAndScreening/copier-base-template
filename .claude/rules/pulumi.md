---
paths:
  - "infrastructure/**/*.py"
---
# Pulumi

- Unit test the logic in a Pulumi program (matching, deduplication, validation, calculations), not its wiring. Wiring includes passing an argument to a resource and converting it to the form the resource takes, such as a bool to `"true"` or a list to JSON. Don't write a test that only shows a resource got what the code passes it: `pulumi preview` already shows that.
- When coverage flags code that only wires resources together, exclude it instead of writing a mock-heavy test for it. Use `# pragma: no cover # <reason>` on the method or block, or `# pragma: exclude file # <reason>` when the whole file is wiring, with a reason of at least two space-separated words. Never exclude code that makes a decision (a branch, matching, a computed value), including inside a `ComponentResource`: test it, moving it into a plain function where that avoids mocking Pulumi.
- The case of a stack output's name says who relies on it. When several do, use the one furthest from the stack:
  - `SCREAMING-KEBAB-CASE`: something outside this repository depends on the output, either by reading it by name or by holding its own copy of the value (such as a script with an SSM parameter path written into it). This repository's CI cannot catch a break in either. Put a comment on the export saying what depends on it and how.
    - Changing the value: ask the user first, even when the change is a side effect of another edit, such as renaming the resource the value comes from.
    - Changing the name: everything that reads the output by name has to be updated with it, so list those readers for the user before renaming.
  - `kebab-case`: another stack in this repository references it, so treat it as a public API.
  - `-leading-hyphen-kebab-case`: only this stack's own integration or E2E tests reference it, or it is there for people to read.
