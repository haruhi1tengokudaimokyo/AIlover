from django.db import models


class QQSession(models.Model):
    scope = models.CharField(max_length=64, primary_key=True)
    role = models.CharField(max_length=16)
