# Feature components

Group components here by the feature they implement. Keep API queries, permissions, domain types, and feature state
near the pages that use them. Split a feature into smaller components when those pieces have separate responsibilities,
not to give every JSX fragment an atomic label.

Put reusable, domain-neutral presentation in `src/ui`:

- Use `ui/atoms` for one control or visual primitive.
- Use `ui/molecules` for a focused combination of primitives.
- Use `ui/organisms` for a reusable section or interaction.
- Use `ui/templates` for a page layout.

Feature components may compose any shared UI layer. Shared UI must not import from this directory. Keep helpers that
do not render JSX in a feature module or `src/lib`, depending on whether they are domain-specific or shared.
