"""Select widget that renders grouped choices as <optgroup>s, except the "" group (plain options, e.g. a blank)."""
from markupsafe import Markup
from wtforms.widgets import Select, html_params


class GroupedSelect(Select):
    def __call__(self, field, **kwargs):
        if not field.has_groups():
            return super().__call__(field, **kwargs)
        kwargs.setdefault("id", field.id)
        html = [f"<select {html_params(name=field.name, **kwargs)}>"]
        for group, choices in field.iter_groups():
            if group:
                html.append(f"<optgroup {html_params(label=group)}>")
            for val, label, selected, render_kw in choices:
                html.append(self.render_option(val, label, selected, **render_kw))
            if group:
                html.append("</optgroup>")
        html.append("</select>")
        return Markup("".join(html))
