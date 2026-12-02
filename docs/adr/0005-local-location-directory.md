# A local Location directory makes order history searchable

Customer Resolution needs to search order history by company name and address, but the only order-history access available to ALC answers lookups by order number (exact or prefix) and nothing else. ALC therefore keeps a **Location directory**: a minimised local copy of recent order history (Customer, Location, container, waste type, Disposer, last order), refreshed on a schedule by scanning recent order numbers, and searched locally. Orders cited by number in a mail are still looked up live.

This deliberately bends the original intent of not storing order data. We accepted it over the alternatives: asking every Sender for an order number (most do not have one to hand), or blocking Customer Resolution on direct warehouse access.

## Consequences

- The directory holds business data and Location addresses, but no contact persons, phone numbers or email addresses; those fields are dropped at import.
- Entries not seen in a refresh for 13 months are deleted.
- The directory is only as fresh as its last refresh; its age is shown on the Architecture page.
- If searchable read access to order history becomes available, the directory is replaced by a live adapter behind the same interface and this ADR is superseded.
