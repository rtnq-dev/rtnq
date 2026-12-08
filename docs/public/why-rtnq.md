# Why RTNQ?

Python provides a language, standard library and broad ecosystem.
Developers can implement temporal behavior using ordinary Python,
databases and existing libraries. RTNQ does not claim that such behavior
is impossible in Python or that event sourcing is new.

The distinction is the programming model: a framework combining managed
state and versioned actions with explicit LIVE, REPLAY, SIMULATE and
CORRECT workflows. The intention is to reuse supported business logic
rather than repeatedly implement historical reconstruction, transaction
boundaries, preview isolation and correction reconciliation in each
application.

## What we aim to demonstrate

A useful comparison should implement equivalent business behavior, persistence, historical reads, replay, scenario isolation and correction, including failure cases. Measure application-level code, runtime costs and resource use separately. Line counts alone do not measure developer productivity. Generic temporal infrastructure can add runtime and storage overhead; RTNQ makes no framework-wide performance or productivity claim.

Public, reproducible benchmark results and independent developer studies are future work. Historical internal measurements are not presented as release evidence.

RTNQ's goal is less application-level temporal infrastructure with explicit
semantics and ordinary Python compatibility, not to make every Python
operation faster or replace every existing framework.
