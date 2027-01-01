# Engineering guidance

Follow Neil Smith's [AI Engineering Principles](https://github.com/nsmithuk/ai-engineering-principles/blob/main/AGENT-PRINCIPLES.md).

Read WHY.md and the acceptance tests before changing session behaviour.
Keep the shared session lifecycle backend-independent and the contract tests
running against every supported backend. Don't introduce mandatory backend
SDK dependencies: consumers should install only the extra they need.

Prefer descriptive names over acronyms or unexplained abbreviations, so a
new reader can understand an identifier without looking up its meaning.
