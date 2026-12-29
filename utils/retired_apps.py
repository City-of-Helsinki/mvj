from django.apps import AppConfig


class RetiredFormsConfig(AppConfig):
    name = "utils.retired_forms"
    label = "forms"
    verbose_name = "Forms migration history"


class RetiredPlotsearchConfig(AppConfig):
    name = "utils.retired_plotsearch"
    label = "plotsearch"
    verbose_name = "Plotsearch migration history"
