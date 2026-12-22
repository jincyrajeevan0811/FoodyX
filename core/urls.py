from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from . import views

app_name = "core"

urlpatterns = [
    path("", views.landing, name="landing"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("signup/", views.signup, name="signup"),
    path("go/", views.home_redirect, name="home_redirect"),
    path("no-access/", views.no_access, name="no_access"),
    path("forgot-password/", views.forgot_password, name="forgot_password"),
    path("reset/<uidb64>/<token>/", auth_views.PasswordResetConfirmView.as_view(
        template_name="public/reset_password.html", success_url=reverse_lazy("core:password_reset_done"),
        post_reset_login=False), name="password_reset_confirm"),
    path("reset/done/", views.password_reset_done, name="password_reset_done"),
    path("account/", views.profile, name="profile"),
    path("legal/<slug:page>/", views.legal, name="legal"),
]
