package app.own.shell;

import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Where a link goes. The same list of schemes as {@code app/src/lib/links.ts}. */
final class Links {
    private static final Pattern WEB = Pattern.compile("([Hh][Tt][Tt][Pp][Ss]?)://([^/?#\\\\]*).*", Pattern.DOTALL);
    private static final Pattern PLACE = Pattern.compile("(\\[[0-9A-Fa-f:.]+\\]|[^:\\[\\]\\s]+)(?::([0-9]{0,5}))?");
    private static final Pattern DISCORD = Pattern.compile("[Dd][Ii][Ss][Cc][Oo][Rr][Dd]://[^/?#\\s]+.*", Pattern.DOTALL);

    enum To {
        /** Stays in this app. */
        INSIDE,
        /** The browser or Discord. */
        OUTSIDE,
        NOWHERE
    }

    private Links() {}

    /**
     * {@code own} is the address in use, or null. Compared as a whole: scheme,
     * name and port. A prefix would let a lookalike in.
     */
    static To whereTo(String own, String url) {
        if (url == null) return To.NOWHERE;
        Matcher web = WEB.matcher(url);
        if (!web.matches()) return DISCORD.matcher(url).matches() ? To.OUTSIDE : To.NOWHERE;
        String authority = web.group(2);
        int user = authority.lastIndexOf('@');
        Matcher place = PLACE.matcher(authority.substring(user + 1));
        if (!place.matches()) return To.NOWHERE;
        boolean secure = web.group(1).equalsIgnoreCase("https");
        int usual = secure ? 443 : 80;
        String digits = place.group(2);
        int port = digits == null || digits.isEmpty() ? usual : Integer.parseInt(digits);
        if (port > 65535) return To.NOWHERE;
        String origin = (secure ? "https" : "http") + "://" + place.group(1).toLowerCase(Locale.ROOT)
                + (port == usual ? "" : ":" + port);
        return user < 0 && origin.equals(own) ? To.INSIDE : To.OUTSIDE;
    }

    static boolean isOwn(String own, String url) {
        return whereTo(own, url) == To.INSIDE;
    }
}
