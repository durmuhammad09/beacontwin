"""
Core domain engine.

Pure business logic (risk rules, forecasting, inventory policy,
simulation) plus tenant-scoped services that load data for it.
The API, the AI assistant and the health check all use this
package, so every rule exists in exactly one place.
"""
