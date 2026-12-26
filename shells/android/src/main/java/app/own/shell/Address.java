package app.own.shell;

import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * What this app takes for an address and a code. No Android in here, so it is
 * tested without a phone. {@code shells/desktop/rules.js} says the same for the
 * desktop, and {@code shells/address-cases.json} holds both to it.
 */
final class Address {
    // Without CASE_INSENSITIVE: Android then also takes letters for a k or an s
    // that only look like one, and Java on a PC, where the tests run, does not.
    private static final Pattern ADDRESS = Pattern.compile(
            "(?:([Hh][Tt][Tt][Pp][Ss]?)://)?([A-Za-z0-9.\\-]+)(?::([0-9]{1,5}))?/?(?:#(\\S*))?");
    private static final Pattern TAILNET = Pattern.compile("(?:[a-z0-9](?:[a-z0-9\\-]{0,61}[a-z0-9])?\\.)+ts\\.net");
    private static final Pattern AROUND = Pattern.compile("^[\\s\\h]+|[\\s\\h]+$");
    private static final Pattern PAIR = Pattern.compile("/pair/([^/?]*)");
    private static final Pattern CODE = Pattern.compile("[A-Za-z0-9]{6,12}");

    enum Refused {
        /** The right place, but without https. */
        HTTP,
        OTHER
    }

    /** Scheme, name and port, the way a browser writes an origin. Null when refused. */
    final String address;
    /** What a pairing link had in it, or null. */
    final String code;
    final Refused refused;

    private Address(String address, String code, Refused refused) {
        this.address = address;
        this.code = code;
        this.refused = refused;
    }

    /** {@code local} also lets in http on this device itself, for a debug build. */
    static Address read(String text, boolean local) {
        Matcher found = ADDRESS.matcher(text == null ? "" : AROUND.matcher(text).replaceAll(""));
        if (!found.matches()) return no(Refused.OTHER);
        boolean secure = !"http".equalsIgnoreCase(found.group(1));
        String host = found.group(2).toLowerCase(Locale.ROOT);
        int usual = secure ? 443 : 80;
        int port = found.group(3) == null ? usual : Integer.parseInt(found.group(3));
        if (port < 1 || port > 65535) return no(Refused.OTHER);
        boolean tailnet = TAILNET.matcher(host).matches();
        if (secure ? !tailnet : !(local && (host.equals("localhost") || host.equals("127.0.0.1")))) {
            return no(!secure && tailnet ? Refused.HTTP : Refused.OTHER);
        }
        Matcher pair = PAIR.matcher(found.group(4) == null ? "" : found.group(4));
        return new Address(
                (secure ? "https" : "http") + "://" + host + (port == usual ? "" : ":" + port),
                pair.matches() ? code(pair.group(1)) : null, null);
    }

    private static Address no(Refused why) {
        return new Address(null, null, why);
    }

    /** A code as it was meant, or null when it is none. */
    static String code(String text) {
        String code = text == null ? "" : text.replaceAll("[\\-\\s\\h]", "");
        return CODE.matcher(code).matches() ? code.toUpperCase(Locale.ROOT) : null;
    }

    /** Name and port of an address, for the owner to look at. */
    static String host(String address) {
        return address.substring(address.indexOf("://") + 3);
    }
}
