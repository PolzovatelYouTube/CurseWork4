from django.shortcuts import render
from .author import AUTHOR
from .permissions import ROLES, role_required


@role_required(*ROLES)
def about_author(request):
    return render(request, "common/about_author.html", {"author": AUTHOR})
