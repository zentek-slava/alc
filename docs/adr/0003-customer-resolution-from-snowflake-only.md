# Customer Resolution uses Snowflake only and never asks for a customer number

The agent resolves a Sender to a Customer and Location from the mail's content (company name, signature, address, references to earlier orders) against the order history in Snowflake. We rejected looking up the sender address in Salesforce, and we never ask for a customer number because Senders do not know it; when resolution is unclear the agent asks once for a previous order, the Location or other identifying details, then hands the draft to a human.
