import argparse
import json
from app.config import get_settings
from app.services.google_play import GooglePlayClient


def main():
    parser = argparse.ArgumentParser(description="Inspect a Google Play GPA order")
    parser.add_argument("order_id")
    args = parser.parse_args()
    settings = get_settings()
    client = GooglePlayClient(settings.package_name, settings.service_account_file)
    result = client.verify_and_extract(args.order_id)
    print("Order:", args.order_id)
    print("State:", result["google_state"])
    print("Gross:", result["gross_amount"], result["currency_code"])
    print("Tax:", result["tax_amount"])
    print("Products:", result["product_id"])
    print(json.dumps(result["raw"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
