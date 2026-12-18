from nepsepy import NepseClient

client = NepseClient()
rows = client.today_price_all()

print("TOTAL ROWS:", len(rows))
print("FIRST ROW KEYS:", list(rows[0].keys()))
print("FIRST ROW:", rows[0])

for row in rows:
    symbol = (
        row.get("symbol")
        or row.get("securitySymbol")
        or row.get("stockSymbol")
    )
    if symbol == "NABIL":
        print("NABIL ROW:", row)
        break

print("Today test finished.")