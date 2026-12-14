from pathlib import Path
from decimal import Decimal
import httplib2
from google_auth_httplib2 import AuthorizedHttp
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/androidpublisher"]


class GooglePlayClient:
    def __init__(self, package_name: str, credentials_file: str, product_value_map=None):
        path = Path(credentials_file)
        if not path.exists():
            raise RuntimeError(f"Service account JSON missing: {path}")
        credentials = service_account.Credentials.from_service_account_file(str(path), scopes=SCOPES)
        authorized_http = AuthorizedHttp(credentials, http=httplib2.Http(timeout=20))
        self.api = build("androidpublisher", "v3", http=authorized_http, cache_discovery=False)
        self.package_name = package_name
        self.product_value_map = product_value_map or {}

    @staticmethod
    def money(obj):
        if not obj:
            return None, None
        currency = obj.get("currencyCode")
        units = Decimal(str(obj.get("units", "0")))
        nanos = Decimal(str(obj.get("nanos", 0))) / Decimal("1000000000")
        amount = units + nanos
        if not amount.is_finite():
            raise ValueError("Google Play returned a non-finite monetary amount.")
        return currency, amount

    def get_order(self, order_id: str):
        try:
            return self.api.orders().get(packageName=self.package_name, orderId=order_id).execute(num_retries=2)
        except HttpError as exc:
            status = getattr(exc.resp, "status", "?")
            if status == 404:
                raise ValueError("Google Play-তে এই GPA Order ID পাওয়া যায়নি।")
            if status in (401, 403):
                raise RuntimeError("Google API permission/authentication error. Play Console access পরীক্ষা করুন।")
            raise RuntimeError(f"Google Play API error: HTTP {status}")
        except Exception as exc:
            raise RuntimeError("Google Play request failed; try again later.") from exc

    def verify_and_extract(self, order_id: str):
        order_id = order_id.strip()
        data = self.get_order(order_id)
        currency, gross = self.money(data.get("total"))
        tax_currency, tax = self.money(data.get("tax"))
        state = str(data.get("state", "UNKNOWN")).upper()
        if not currency or gross is None or gross <= 0:
            raise ValueError("Gross total পাওয়া যায়নি; Admin review প্রয়োজন।")
        if tax_currency and tax_currency != currency:
            raise ValueError("Tax currency mismatch; Admin review প্রয়োজন।")
        if state != "PROCESSED":
            raise ValueError(f"Order state {state}; Reward দেওয়া যাবে না।")
        items = data.get("lineItems") or []
        if not items:
            raise ValueError("Product information missing.")
        products, line_sum = [], Decimal("0")
        listing_sum = Decimal("0")
        listing_count = 0
        listing_currency = currency
        mapped_sum = Decimal("0")
        mapped_count = 0
        for item in items:
            product_id = str(item.get("productId") or item.get("sku") or "unknown")
            products.append(product_id)
            quantity = int((item.get("oneTimePurchaseDetails") or {}).get("quantity", 1) or 1)
            if quantity < 1:
                raise ValueError("Invalid product quantity; Admin review প্রয়োজন।")
            product_map = getattr(self, "product_value_map", {})
            if product_map:
                if product_id not in product_map:
                    raise ValueError(f"Unknown product {product_id}; product denomination mapping required.")
                mapped_sum += Decimal(str(product_map[product_id])) * quantity
                mapped_count += 1
            item_currency, item_total = self.money(item.get("total"))
            if item_currency and item_currency != currency:
                raise ValueError("Line item currency mismatch.")
            if item_total is not None:
                line_sum += item_total
            price_currency, listing_price = self.money(item.get("listingPrice"))
            if price_currency and price_currency != currency:
                raise ValueError("Listing price currency mismatch.")
            if listing_price is not None:
                listing_sum += listing_price
                listing_count += 1
        if line_sum and line_sum != gross:
            raise ValueError("Order total ও line item total mismatch; Admin review প্রয়োজন।")
        product_map = getattr(self, "product_value_map", {})
        if product_map and mapped_count == len(items):
            reward_basis = mapped_sum
            reward_basis_currency = "USD"
            reward_basis_source = "product_mapping"
        else:
            reward_basis = listing_sum if listing_count == len(items) else gross
            reward_basis_currency = listing_currency
            reward_basis_source = "listing_price" if listing_count == len(items) else "charged_total"
        return {
            "raw": data,
            "purchase_time": data.get("purchaseCompletionTime") or data.get("createTime") or data.get("purchaseTimeMillis"),
            "currency_code": currency,
            "gross_amount": gross,
            "reward_basis_amount": reward_basis,
            "reward_basis_currency": reward_basis_currency,
            "reward_basis_source": reward_basis_source,
            "tax_amount": tax,
            "google_state": state,
            "product_id": ",".join(products),
            "product_name": ", ".join(products),
            "order_id": order_id,
        }

    def inspect_order(self, order_id: str):
        data = self.get_order(order_id.strip())
        currency, gross = self.money(data.get("total"))
        state = str(data.get("state", "UNKNOWN")).upper()
        return {"raw": data, "currency_code": currency, "gross_amount": gross, "google_state": state}
