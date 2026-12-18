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
        ]

    def __str__(self):
        return (
            f"{self.date} {self.company.symbol} "
            f"broker {self.broker.code} net {self.net_quantity}"
        )