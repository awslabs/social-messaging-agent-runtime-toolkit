---
name: product_cards
description: Show one to three products with show_product_cards when a shopper asks for recommendations, prices or a comparison.
---

# Product cards

Call `show_product_cards(products=[...])` once per turn with one to three records from the project's product source. If there are more matches, ask the shopper to narrow the selection or offer to show more on the next turn. Each product can produce two WhatsApp messages.

- Keep the original field names and values. Never invent a price, currency, image, link or product ID. Omit a missing image or link. If a required field is missing, get it from the source before retrying.
- Use a short title. The title and price together must fit the 1,024-character image caption. Use only image keys under `images/` in the stack's media bucket. Never supply a presigned URL.
- The cards arrive before your final text. Do not repeat their contents. A missing image produces a text card. A link opens the product page and does not confirm a purchase.
- A reply such as `[Button reply: View details #2]` refers to the second product shown. Use the displayed order. If the selection is unclear, ask which product the shopper means.
