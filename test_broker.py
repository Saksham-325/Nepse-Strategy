from nepsepy import NepseClient

client = NepseClient()

for size in (100, 500, 1000):
    data = client.floorsheets(page=1, size=size)
    rows = data["floorsheets"]["content"]
    print(
        "requested size:", size,
        "rows received:", len(rows),
        "totalPages:", data["floorsheets"]["totalPages"],
    )

print("Page size test finished.")