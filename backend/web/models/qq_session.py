from django.db import models


class QQSession(models.Model):
    scope = models.CharField(max_length=64, primary_key=True)
    role = models.CharField(max_length=16)


class QQReplyLink(models.Model):
    room = models.CharField(max_length=64)
    reply_id = models.BigIntegerField()
    message = models.ForeignKey('web.Message', on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('room', 'reply_id'), name='unique_qq_room_reply')]
