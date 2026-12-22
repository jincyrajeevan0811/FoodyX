from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "Accounts"

    def ready(self):
        _default_autocomplete()


AUTOCOMPLETE_BY_NAME = {
    "first_name": "given-name", "last_name": "family-name", "name": "off", "email": "email",
    "phone": "tel", "address": "street-address", "city": "address-level2", "owner_name": "name",
    "username": "username",
}


def _default_autocomplete():
    """Give every Django form input an autocomplete hint (a sensible one for
    names, email and phone; "off" for business fields such as prices and
    GSTIN so the browser doesn't offer the user's personal details there)."""
    from django import forms

    original = forms.BaseForm.__init__
    if getattr(original, "_fx_autocomplete", False):
        return

    def __init__(self, *args, **kwargs):
        original(self, *args, **kwargs)
        for name, field in self.fields.items():
            w = field.widget
            if isinstance(w, (forms.HiddenInput, forms.CheckboxInput, forms.RadioSelect,
                              forms.CheckboxSelectMultiple, forms.FileInput)):
                continue
            if "autocomplete" not in w.attrs:
                if isinstance(w, forms.PasswordInput):
                    w.attrs["autocomplete"] = "new-password"
                else:
                    w.attrs["autocomplete"] = AUTOCOMPLETE_BY_NAME.get(name, "off")
            if name == "phone" and isinstance(w, forms.TextInput) and w.input_type == "text":
                w.input_type = "tel"
                w.attrs.setdefault("inputmode", "tel")

    __init__._fx_autocomplete = True
    forms.BaseForm.__init__ = __init__
