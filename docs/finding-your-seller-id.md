# Finding your seller id

[Back to the README](../README.md)

`seller_id` is the seller id Amazon also calls the merchant token: 14 characters beginning with
`A`. Listings Items, `asin-for-sku` and `catalog-search --type SKU` need it, and no SP-API operation
returns it to you directly (Sellers `getAccount` has no such field).

Seller Central's account details page (`https://sellercentral-europe.amazon.com/account/details`
for the European stores) is not the place to copy it from: it shows more than one identifier of
that shape, and the one labelled "Kontokennung" (account identifier) on the German page was refused
with HTTP 400 "Invalid 'sellerId' provided".

The id appears on your own offers instead. Every offer lists the `SellerId` of the seller behind
it, so the ASINs of your recent orders lead to it. Listings Items answers only for the seller your
credentials belong to, which picks yours out of the other sellers of the same products:

```python
from datetime import UTC, datetime, timedelta

from lib_amazon_api.apis.listings_items_2021_08_01 import ListingsItems20210801Client
from lib_amazon_api.apis.orders_2026_01_01 import Orders20260101Client
from lib_amazon_api.apis.product_pricing_v0 import ProductPricingV0Client
from lib_amazon_api.apis.product_pricing_v0.models import GetItemOffersItemCondition
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.domain.errors import ApiError

MARKETPLACE = "A1PA6795UKMFR9"  # the store your orders come from, here amazon.de

settings = load_settings()
with create_transport(settings) as transport:
    # 1. The ASINs of your recent orders: you sell each of them.
    orders = Orders20260101Client(transport).search_orders(
        created_after=datetime.now(UTC) - timedelta(days=30), marketplace_ids=[MARKETPLACE], max_results_per_page=5
    )
    asins = {item.product.asin for order in orders.orders or [] for item in order.order_items or [] if item.product and item.product.asin}
    # 2. The sellers offering those ASINs: one of them is you.
    candidates: set[str] = set()
    for asin in sorted(asins)[:3]:
        offers = ProductPricingV0Client(transport).get_item_offers(marketplace_id=MARKETPLACE, asin=asin, item_condition=GetItemOffersItemCondition.NEW)
        candidates |= {offer.seller_id for offer in (offers.payload.offers if offers.payload else None) or [] if offer.seller_id}
    # 3. Listings Items answers only for the seller your credentials belong to.
    for candidate in sorted(candidates):
        try:
            ListingsItems20210801Client(transport).search_listings_items(seller_id=candidate, marketplace_ids=[MARKETPLACE], page_size=1)
        except ApiError:
            continue
        print("your seller id:", candidate)
```

It sends one `searchOrders`, up to three `getItemOffers` (at most one every two seconds) and one
`searchListingsItems` per seller found, and needs an order of the last 30 days in that store. The
seller profile `https://www.amazon.de/sp?seller=<id>` (the TLD of your store) then shows your shop.
