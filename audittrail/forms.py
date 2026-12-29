from django import forms


class AuditTrailSearchForm(forms.Form):
    type = forms.ChoiceField(
        label="Type",
        required=True,
        choices=(
            ("lease", "Lease"),
            ("contact", "Contact"),
        ),
    )
    id = forms.IntegerField(label="Id", required=True)
