Do not follow ``file:`` links found on index pages served over http(s);
they are now skipped with a warning, matching the existing refusal to
follow redirects to non-http(s) locations. ``file:`` links on local
pages, such as a local index, are unaffected.
