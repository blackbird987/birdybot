package app.own.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.Test;

/** Every case the desktop app is tested with as well. */
public class RulesTest {
    private static List<JSONObject> cases(String kind) throws Exception {
        JSONArray found = new JSONObject(new String(Files.readAllBytes(Paths.get(System.getProperty("address.cases"))), StandardCharsets.UTF_8)).getJSONArray(kind);
        List<JSONObject> cases = new ArrayList<>();
        for (int i = 0; i < found.length(); i++) cases.add(found.getJSONObject(i));
        return cases;
    }

    @Test
    public void addresses() throws Exception {
        List<JSONObject> cases = cases("addresses");
        assertTrue(cases.size() > 50);
        for (JSONObject one : cases) {
            String text = one.getString("text");
            Address read = Address.read(text, one.optBoolean("local"));
            String refused = one.optString("refused", null);
            assertEquals(text, refused == null ? null : Address.Refused.valueOf(refused.toUpperCase(Locale.ROOT)), read.refused);
            assertEquals(text, one.optString("address", null), read.address);
            assertEquals(text, one.optString("code", null), read.code);
            if (read.address != null) {
                assertEquals(URI.create(read.address).getAuthority(), Address.host(read.address));
                assertTrue(Links.isOwn(read.address, read.address + "/#/pair/x"));
            }
        }
        assertEquals(Address.Refused.OTHER, Address.read(null, false).refused);
    }

    @Test
    public void codes() throws Exception {
        for (JSONObject one : cases("codes")) {
            assertEquals(one.getString("text"), one.isNull("code") ? null : one.getString("code"), Address.code(one.getString("text")));
        }
        assertNull(Address.code(null));
    }

    @Test
    public void links() throws Exception {
        for (JSONObject one : cases("links")) {
            Links.To to = Links.To.valueOf(one.getString("goes").toUpperCase(Locale.ROOT));
            assertEquals(one.getString("url"), to, Links.whereTo(one.getString("own"), one.getString("url")));
        }
        assertEquals(Links.To.OUTSIDE, Links.whereTo(null, "https://box.example.ts.net/"));
        assertEquals(Links.To.NOWHERE, Links.whereTo(null, "null"));
        assertFalse(Links.isOwn(null, null));
    }
}
