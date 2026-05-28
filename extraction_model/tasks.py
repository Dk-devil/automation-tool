from celery import shared_task
from django.core.mail import EmailMultiAlternatives
from django.conf import settings


@shared_task
def send_reset_email_task(subject, body, html_message, from_email, to_email):
    print("send_reset_email_task started")

    print("Subject:", subject)
    print("From Email:", from_email)
    print("To Email:", to_email)

    try:
        print("Creating EmailMultiAlternatives object")

        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=body,
            from_email=from_email,
            to=[to_email],
        )

        print("Attaching HTML alternative")

        email_msg.attach_alternative(html_message, "text/html")

        print("Sending email...")

        email_msg.send()

        print("Email sent successfully")

    except Exception as e:
        print("Error while sending email:", str(e))
        raise e