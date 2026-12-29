from django.db import models


class Company(models.Model):
    symbol = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=200)
    security_id = models.IntegerField(null=True, blank=True, unique=True)
    sector = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["symbol"]

    def __str__(self):
        return f"{self.symbol} - {self.name}"


class DailyPrice(models.Model):
    class Source(models.TextChoices):
        NEPSE = "nepse", "NEPSE"
        DATASET = "dataset", "Open dataset"
        MANUAL = "manual", "Manual"

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="prices"
    )
    date = models.DateField()
    open = models.DecimalField(max_digits=12, decimal_places=2)
    high = models.DecimalField(max_digits=12, decimal_places=2)
    low = models.DecimalField(max_digits=12, decimal_places=2)
    close = models.DecimalField(max_digits=12, decimal_places=2)
    volume = models.BigIntegerField(default=0)
    # Exchange % change vs ADJUSTED previous close. On a bonus/right
    # ex-date this differs from the raw close-to-close change, which
    # is how adjusted prices are detected exactly (see adjusted.py).
    per_change = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )
    turnover = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True
    )
    source = models.CharField(
        max_length=20, choices=Source.choices, default=Source.NEPSE
    )

    class Meta:
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "date"], name="unique_company_date_price"
            )
        ]
        indexes = [
            models.Index(fields=["company", "-date"]),
            models.Index(fields=["date"]),
            models.Index(fields=["company", "low", "high"],
                         name="price_company_low_high_idx"),
        ]

    def __str__(self):
        return f"{self.company.symbol} {self.date} close={self.close}"




class Broker(models.Model):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.name}"


class BrokerDailySummary(models.Model):
    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="broker_summaries"
    )
    broker = models.ForeignKey(
        Broker, on_delete=models.CASCADE, related_name="daily_summaries"
    )
    date = models.DateField()
    buy_quantity = models.BigIntegerField(default=0)
    sell_quantity = models.BigIntegerField(default=0)
    net_quantity = models.BigIntegerField(default=0)
    buy_amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0
    )
    sell_amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0
    )
    net_amount = models.DecimalField(
        max_digits=18, decimal_places=2, default=0
    )
    buy_trades = models.IntegerField(default=0)
    sell_trades = models.IntegerField(default=0)

    class Meta:
        ordering = ["-date", "-net_quantity"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "broker", "date"],
                name="unique_company_broker_date_summary",
            )
        ]
        indexes = [
            models.Index(fields=["company", "-date"]),
            models.Index(fields=["broker", "-date"]),
            models.Index(fields=["date"]),
            # Covering index for Broker Zone market-wide aggregation:
            # date-range GROUP BY company/broker reads only this index
            # instead of 100k+ table lookups on 2.8M summary rows.
            models.Index(
                fields=["date", "company", "broker"],
                include=[
                    "buy_quantity", "sell_quantity", "net_quantity",
                    "buy_amount", "sell_amount", "net_amount",
                    "buy_trades", "sell_trades",
                ],
                name="broker_summary_cover_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.date} {self.company.symbol} "
            f"broker {self.broker.code} net {self.net_quantity}"
        )

class Prediction(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending Entry"),
        ("active", "Active"),
        ("target_1", "Target 1 Hit"),
        ("target_2", "Target 2 Hit"),
        ("stop_loss", "Stop Loss Hit"),
        ("expired", "Expired"),
        ("no_entry", "No Entry - FOMO Avoided"),
    ]

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="predictions"
    )
    signal_date = models.DateField()
    source = models.CharField(max_length=100)
    score = models.IntegerField(default=0)
    close_price = models.DecimalField(max_digits=12, decimal_places=2)
    buy_low = models.DecimalField(max_digits=12, decimal_places=2)
    buy_high = models.DecimalField(max_digits=12, decimal_places=2)
    entry_ref = models.DecimalField(max_digits=12, decimal_places=2)
    stop_loss = models.DecimalField(max_digits=12, decimal_places=2)
    target_1 = models.DecimalField(max_digits=12, decimal_places=2)
    target_2 = models.DecimalField(max_digits=12, decimal_places=2)
    units = models.IntegerField(default=0)
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default="pending"
    )
    entry_date = models.DateField(null=True, blank=True)
    entry_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    exit_date = models.DateField(null=True, blank=True)
    exit_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    profit_percent = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )
    highest_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    lowest_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    reasons = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-signal_date", "-score"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "signal_date", "source"],
                name="unique_prediction_per_day_source",
            )
        ]

    def __str__(self):
        return (
            f"{self.company.symbol} {self.signal_date} "
            f"{self.source} {self.status}"
        )


class PortfolioHolding(models.Model):
    company = models.OneToOneField(
        Company,
        on_delete=models.CASCADE,
        related_name="portfolio_holding",
    )
    manual_wacc = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="WACC from MeroShare. Leave blank for auto WACC.",
    )
    target_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    stop_loss = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Portfolio {self.company.symbol}"


class HoldingPurchase(models.Model):
    holding = models.ForeignKey(
        PortfolioHolding,
        on_delete=models.CASCADE,
        related_name="purchases",
    )
    buy_date = models.DateField()
    units = models.PositiveIntegerField()
    buy_price = models.DecimalField(max_digits=12, decimal_places=2)
    buying_charges = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Total buying commission/charges in rupees",
    )
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["buy_date", "id"]

    def __str__(self):
        return (
            f"{self.holding.company.symbol} "
            f"{self.units} @ {self.buy_price}"
        )

class MarketEvent(models.Model):
    class Category(models.TextChoices):
        MONETARY_POLICY = "monetary_policy", "Monetary Policy"
        BUDGET = "budget", "Budget / Economic Speech"
        AGM = "agm", "AGM"
        DIVIDEND = "dividend", "Dividend / Book Closure"
        RESULTS = "results", "Quarterly / Annual Results"
        RIGHTS = "rights", "Rights / Bonus Issue"
        COMPANY = "company", "Company News"
        MACRO = "macro", "Macro / Policy"
        SECTOR = "sector", "Sector News"

    class Impact(models.TextChoices):
        POSITIVE = "positive", "Positive"
        NEGATIVE = "negative", "Negative"
        NEUTRAL = "neutral", "Neutral"
        UNCERTAIN = "uncertain", "Uncertain"

    title = models.CharField(max_length=255)
    category = models.CharField(max_length=30, choices=Category.choices)
    event_date = models.DateField()
    company = models.ForeignKey(
        Company, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="events",
    )
    sector = models.CharField(max_length=100, blank=True)
    impact = models.CharField(
        max_length=20, choices=Impact.choices, default=Impact.UNCERTAIN
    )
    verified = models.BooleanField(
        default=False,
        help_text="True only when checked against an official/reliable source.",
    )
    source_name = models.CharField(max_length=150, blank=True)
    source_url = models.URLField(blank=True)
    summary = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["event_date", "-created_at"]
        indexes = [models.Index(fields=["event_date"]), models.Index(fields=["category", "event_date"])]

    def __str__(self):
        return f"{self.event_date} {self.title}"


class FloorsheetContract(models.Model):
    """One executed floorsheet contract.

    Optional/archival: Broker Zone uses these rows, when present, to split
    raw broker-client flow into small-contract, bulk, cross and adjusted
    flow.  Absence of rows means volume quality is unknown, never guessed.
    """

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="floorsheet_contracts"
    )
    date = models.DateField()
    contract_id = models.CharField(max_length=80, blank=True)
    buyer_broker = models.ForeignKey(
        Broker, on_delete=models.CASCADE, related_name="contracts_bought"
    )
    seller_broker = models.ForeignKey(
        Broker, on_delete=models.CASCADE, related_name="contracts_sold"
    )
    quantity = models.BigIntegerField()
    rate = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    source = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-date", "-quantity"]
        indexes = [
            models.Index(fields=["company", "-date"]),
            models.Index(fields=["date"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["date", "contract_id"],
                condition=models.Q(contract_id__gt=""),
                name="unique_floorsheet_contract_id_per_date",
            )
        ]

    def __str__(self):
        return f"{self.date} {self.company.symbol} {self.quantity}"


class ShareStructureSnapshot(models.Model):
    """Verified share-structure snapshot; never inferred from flow."""

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="share_structures"
    )
    as_of = models.DateField()
    listed_shares = models.BigIntegerField(null=True, blank=True)
    promoter_shares = models.BigIntegerField(null=True, blank=True)
    public_shares = models.BigIntegerField(null=True, blank=True)
    tradable_float_shares = models.BigIntegerField(null=True, blank=True)
    promoter_lockin_until = models.DateField(null=True, blank=True)
    source_name = models.CharField(max_length=150)
    source_url = models.URLField(blank=True)
    verified = models.BooleanField(default=False)

    class Meta:
        ordering = ["-as_of"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "as_of", "source_name"],
                name="unique_share_structure_snapshot",
            )
        ]

    def __str__(self):
        return f"{self.company.symbol} share structure {self.as_of}"


class PrecomputedSnapshot(models.Model):
    """Persistent precomputed page data (Phase 1 screeners).

    Heavy aggregation runs once in daily_update / precompute_phase1 and
    pages read this single row, so page load never scans millions of
    candle/broker rows. Fingerprint mismatch = stale, recompute once.
    """

    key = models.CharField(max_length=80, unique=True)
    fingerprint = models.CharField(max_length=120)
    payload = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.key} @ {self.fingerprint}"


class IndexDailyPrice(models.Model):
    """Official exchange index OHLC (NEPSE + sector sub-indices).

    Imported from the NEPSE index-history endpoint; values are
    published index points, never a derived constituent series.
    """

    slug = models.CharField(max_length=40, db_index=True)
    exchange_index_id = models.IntegerField(null=True, blank=True)
    date = models.DateField()
    open = models.DecimalField(max_digits=12, decimal_places=2)
    high = models.DecimalField(max_digits=12, decimal_places=2)
    low = models.DecimalField(max_digits=12, decimal_places=2)
    close = models.DecimalField(max_digits=12, decimal_places=2)
    volume = models.BigIntegerField(default=0)
    turnover = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True)
    transactions = models.IntegerField(default=0)
    change = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True)
    per_change = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ["slug", "-date"]
        constraints = [
            models.UniqueConstraint(
                fields=["slug", "date"], name="unique_index_slug_date")
        ]
        indexes = [models.Index(fields=["slug", "-date"], name="idx_slug_date")]

    def __str__(self):
        return f"{self.slug} {self.date} close={self.close}"
