package app.own.shell;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ContentValues;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.graphics.Insets;
import android.media.AudioManager;
import android.media.AudioRecordingConfiguration;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.MediaStore;
import android.view.View;
import android.view.ViewGroup.LayoutParams;
import android.view.WindowInsets;
import android.view.inputmethod.InputMethodManager;
import android.webkit.ConsoleMessage;
import android.webkit.PermissionRequest;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;
import android.window.OnBackInvokedDispatcher;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * The own app as an app on the phone.
 *
 * <p>It shows the page that the bot serves, and that page gets nothing from this
 * app: there is no bridge, and nothing may ever be added with
 * {@code addJavascriptInterface}. Every other screen is in {@link Screens}, and
 * which address and link is good is in {@link Address} and {@link Links}.
 *
 * <p>Why it is built this way: docs/design/shells.md in the bot's repo.
 */
public final class MainActivity extends Activity implements Screens.Actions {
    /** A PC that is off gives no answer at all, and WebView would wait for minutes. */
    private static final long LOAD_MS = 15_000;
    /** How long a page may take to say whether it did something with Back. */
    private static final long BACK_MS = 500;
    /** Android may take a page away when memory is short. More often than this, it says so. */
    private static final long TAKEN_MS = 30_000;
    private static final int ASK_MICROPHONE = 1;
    private static final int PICK_FILES = 2;
    private static final int TAKE_PHOTO = 3;
    private static final String ADDRESS = "address";
    private static final String PLACE = "place";
    private static final String PHOTO = "photo";

    /** Closes the sheet on top, the way Escape does, and says whether there was one. */
    private static final String CLOSE_SHEET = "(function () {"
            + "var open = document.querySelectorAll('dialog[open]'), last = open[open.length - 1];"
            + "if (!last) return false;"
            + "if (last.requestClose) last.requestClose();"
            + "else if (last.dispatchEvent(new Event('cancel', { cancelable: true }))) last.close();"
            + "return true;"
            + "})()";

    private enum Shown { PAGE, START, ASK, WAITING, OFFLINE }

    private final Handler clock = new Handler(Looper.getMainLooper());
    private final Runnable late = () -> offline(false);
    private final Runnable leave = () -> moveTaskToBack(true);
    private final Screens screens = new Screens(this, this);

    private boolean debug;
    private SharedPreferences settings;
    private FrameLayout root;
    /** The page, or null while there is none. */
    private WebView web;
    /** The own screen on top of it, or null. */
    private View own;
    private Shown shown = Shown.PAGE;
    /** Whether the page of the bot is there, behind whatever shows. */
    private boolean ready;
    /** Where the page is, or has to go, from the # on. */
    private String place = "";
    private boolean started;
    /** Whether Android took the page away while nobody was looking at it. */
    private boolean reopen;
    private long taken = -TAKEN_MS;

    /** The address in use, or null. */
    private String address;
    /** What the owner is asked about, until they said yes. */
    private Address asked;
    private String askedCode;

    private AudioManager audio;
    /** The page, while Android asks the owner about the microphone. */
    private PermissionRequest wanted;
    private boolean mayHear;
    /** The page, while the owner picks pictures for it. */
    private ValueCallback<Uri[]> picking;
    /** Where the camera puts the photo it is open for, or null. */
    private Uri photo;
    private final AudioManager.AudioRecordingCallback recording = new AudioManager.AudioRecordingCallback() {
        @Override
        public void onRecordingConfigChanged(List<AudioRecordingConfiguration> now) {
            stayAwake(now);
        }
    };

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        debug = (getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        WebView.setWebContentsDebuggingEnabled(debug);
        settings = getSharedPreferences("settings", MODE_PRIVATE);
        address = Address.read(settings.getString(ADDRESS, ""), debug).address;
        audio = getSystemService(AudioManager.class);
        root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.background));
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            getWindow().setDecorFitsSystemWindows(false);
            root.setOnApplyWindowInsetsListener((view, insets) -> keepClear(insets));
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::goBack);
        }
        setContentView(root);
        if (saved != null) {
            place = saved.getString(PLACE, "");
            String taking = saved.getString(PHOTO);
            if (taking != null) photo = Uri.parse(taking);
        }
        if (saved == null && link(getIntent())) return;
        if (address == null) start(0, "", "");
        else open(place);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        link(intent);
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        // A code is for once, and it is nobody's business afterwards.
        if (!place.startsWith("#/pair")) state.putString(PLACE, place);
        if (photo != null) state.putString(PHOTO, photo.toString());
    }

    @Override
    protected void onStart() {
        super.onStart();
        started = true;
        audio.registerAudioRecordingCallback(recording, clock);
        stayAwake(audio.getActiveRecordingConfigurations());
        if (reopen && !asking()) open(place);
    }

    // There is no onPause here that pauses the page: a recording has to go on.

    @Override
    protected void onStop() {
        started = false;
        audio.unregisterAudioRecordingCallback(recording);
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        clock.removeCallbacksAndMessages(null);
        drop();
        super.onDestroy();
    }

    /** Status bar, camera, navigation bar and keyboard: the page gets the space between them. */
    @SuppressLint("NewApi") // only asked for from Android 11 on
    private WindowInsets keepClear(WindowInsets insets) {
        int kinds = WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime();
        Insets taken = insets.getInsets(kinds);
        root.setPadding(taken.left, taken.top, taken.right, taken.bottom);
        // Newer versions of WebView make room for these themselves, and once is enough.
        return new WindowInsets.Builder(insets).setInsets(kinds, Insets.NONE).build();
    }

    // --- the page of the bot --------------------------------------------------

    /** Always in a new WebView: an old one can hold an error page, or another bot's. */
    @SuppressLint("SetJavaScriptEnabled")
    private void open(String where) {
        drop();
        // Also the place to go when this fails and is tried again.
        place = where;
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.background));
        web.setWebViewClient(new Page());
        web.setWebChromeClient(new Around());
        // The browser has a place for files, and shows what came in.
        web.setDownloadListener((url, agent, disposition, type, length) -> outside(url));
        WebSettings may = web.getSettings();
        may.setJavaScriptEnabled(true);
        may.setDomStorageEnabled(true);
        may.setAllowFileAccess(false);
        may.setAllowContentAccess(false);
        may.setGeolocationEnabled(false);
        may.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        may.setUserAgentString(may.getUserAgentString() + " OwnApp/" + version());
        root.addView(web, 0, new FrameLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT));
        show(Shown.WAITING, screens.waiting(Address.host(address)));
        clock.postDelayed(late, LOAD_MS);
        web.loadUrl(address + "/" + where);
    }

    /** Takes the page away, with everything that still waits for it. */
    private void drop() {
        clock.removeCallbacks(late);
        clock.removeCallbacks(leave);
        ready = false;
        reopen = false;
        answer(false);
        picked(null);
        if (web == null) return;
        WebView old = web;
        web = null;
        root.removeView(old);
        // This can be called from inside one of its own calls.
        clock.post(old::destroy);
    }

    private void arrived() {
        clock.removeCallbacks(late);
        ready = true;
        if (shown == Shown.WAITING) hide();
    }

    private void offline(boolean crashed) {
        drop();
        if (asking()) return;
        show(Shown.OFFLINE, screens.offline(Address.host(address), crashed));
    }

    private void outside(String url) {
        if (Links.whereTo(address, url) == Links.To.NOWHERE) return;
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url).normalizeScheme()).addCategory(Intent.CATEGORY_BROWSABLE));
        } catch (ActivityNotFoundException nobody) {
            Toast.makeText(this, R.string.no_app_for_link, Toast.LENGTH_LONG).show();
        }
    }

    private String version() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (PackageManager.NameNotFoundException never) {
            throw new IllegalStateException(never);
        }
    }

    /** What the page wants to load, and how that ends. */
    private final class Page extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            String url = request.getUrl().toString();
            if (Links.isOwn(address, url)) return false;
            if (view == web && request.isForMainFrame()) {
                // The bot sends nobody anywhere else, so this is not the bot.
                if (request.isRedirect()) offline(false);
                else outside(url);
            }
            return true;
        }

        @Override
        public void doUpdateVisitedHistory(WebView view, String url, boolean again) {
            if (view != web || !Links.isOwn(address, url)) return;
            int hash = url.indexOf('#');
            place = hash < 0 ? "" : url.substring(hash);
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            if (view == web && Links.isOwn(address, url)) arrived();
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (view == web && request.isForMainFrame()) offline(false);
        }

        /** {@code tailscale serve} answers for a bot that is not running, with a 502. */
        @Override
        public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse answer) {
            if (view == web && request.isForMainFrame()) offline(false);
        }

        /** Never accepted, and there is no button for it either. */
        @Override
        public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
            handler.cancel();
            if (view == web && !ready) offline(false);
        }

        @Override
        public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
            if (view != web) return true;
            long now = SystemClock.elapsedRealtime();
            boolean again = !detail.didCrash() && now - taken > TAKEN_MS;
            taken = now;
            if (!again) {
                offline(true);
            } else if (started && !asking()) {
                open(place);
            } else {
                drop();
                reopen = true;
            }
            return true;
        }
    }

    // --- the microphone and pictures ------------------------------------------

    private final class Around extends WebChromeClient {
        /** The microphone and nothing else, for the page of the bot and nobody else. */
        @Override
        public void onPermissionRequest(PermissionRequest request) {
            String[] what = request.getResources();
            if (!Links.isOwn(address, request.getOrigin().toString())
                    || what.length != 1 || !PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(what[0])) {
                request.deny();
                return;
            }
            answer(false);
            wanted = request;
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) answer(true);
            else requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, ASK_MICROPHONE);
        }

        @Override
        public void onPermissionRequestCanceled(PermissionRequest request) {
            if (request == wanted) wanted = null;
        }

        /**
         * Files and pictures, with the picker or the camera of the phone. The page gets what the
         * owner picks there and can't look at anything else, so it takes no permission.
         * A page that never hears how it ended could never ask again.
         */
        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
            picked(null);
            picking = callback;
            if (view != web || !Links.isOwn(address, view.getUrl())) picked(null);
            else if (!params.isCaptureEnabled() || !takePhoto()) pick(params);
            return true;
        }

        /** What a page writes there would otherwise end up in the log of the phone. */
        @Override
        public boolean onConsoleMessage(ConsoleMessage message) {
            return !debug;
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        if (code == ASK_MICROPHONE) answer(results.length == 1 && results[0] == PackageManager.PERMISSION_GRANTED);
    }

    private void answer(boolean yes) {
        if (wanted == null) return;
        PermissionRequest request = wanted;
        wanted = null;
        if (yes) {
            mayHear = true;
            request.grant(new String[] {PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        } else {
            request.deny();
        }
    }

    /** A field that asks for pictures gets the picker with only those. Any other gets every file. */
    private void pick(WebChromeClient.FileChooserParams params) {
        String[] asked = params.getAcceptTypes();
        boolean pictures = asked != null && asked.length > 0 && Arrays.stream(asked).allMatch(one -> one.startsWith("image/"));
        Intent intent = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType(pictures ? "image/*" : "*/*")
                .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE);
        try {
            startActivityForResult(intent, PICK_FILES);
        } catch (ActivityNotFoundException nobody) {
            Toast.makeText(this, R.string.no_app_to_pick, Toast.LENGTH_LONG).show();
            picked(null);
        }
    }

    /**
     * The camera writes into a place that this app made for it among the photos of the
     * phone. Says whether there was one, and a camera to open.
     */
    private boolean takePhoto() {
        ContentValues kind = new ContentValues();
        kind.put(MediaStore.MediaColumns.MIME_TYPE, "image/jpeg");
        try {
            photo = getContentResolver().insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, kind);
            if (photo == null) return false;
            Intent intent = new Intent(MediaStore.ACTION_IMAGE_CAPTURE).putExtra(MediaStore.EXTRA_OUTPUT, photo)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            intent.setClipData(ClipData.newRawUri("", photo));
            startActivityForResult(intent, TAKE_PHOTO);
            return true;
        } catch (ActivityNotFoundException | IllegalArgumentException | IllegalStateException | SecurityException no) {
            forgetPhoto();
            return false;
        }
    }

    /** Leaves no empty photo behind. */
    private void forgetPhoto() {
        if (photo != null) getContentResolver().delete(photo, null, null);
        photo = null;
    }

    @Override
    protected void onActivityResult(int code, int result, Intent data) {
        super.onActivityResult(code, result, data);
        if (code == TAKE_PHOTO) {
            if (result != RESULT_OK) forgetPhoto();
            picked(photo == null ? null : new Uri[] {photo});
            // From here on it is a photo like any other.
            photo = null;
        } else if (code == PICK_FILES) {
            picked(result == RESULT_OK && data != null ? filesIn(data) : null);
        }
    }

    /**
     * Any app can offer itself as the picker. What it gives has to come from an app: a
     * path (file://) could be one of our own files, with the login in it.
     */
    private Uri[] filesIn(Intent data) {
        List<Uri> all = new ArrayList<>();
        ClipData several = data.getClipData();
        if (several == null) all.add(data.getData());
        else for (int i = 0; i < several.getItemCount(); i++) all.add(several.getItemAt(i).getUri());
        all.removeIf(one -> one == null || !"content".equals(one.getScheme()));
        return all.isEmpty() ? null : all.toArray(new Uri[0]);
    }

    /** Null is for nothing. The page can be gone by now, and then nobody waits for it. */
    private void picked(Uri[] files) {
        if (picking == null) return;
        ValueCallback<Uri[]> callback = picking;
        picking = null;
        callback.onReceiveValue(files);
    }

    /**
     * Android stops the microphone of an app when the screen goes off. It does
     * not say which app records, so this only looks once the page could.
     */
    private void stayAwake(List<AudioRecordingConfiguration> now) {
        root.setKeepScreenOn(mayHear && !now.isEmpty());
    }

    // --- the own screens ------------------------------------------------------

    /**
     * Whether the owner is typing an address or is asked about one. Nothing but
     * the owner takes those screens away, whatever happens to the page behind them.
     */
    private boolean asking() {
        return shown == Shown.START || shown == Shown.ASK;
    }

    private void show(Shown what, View screen) {
        closeKeyboard();
        View old = own;
        own = screen;
        shown = what;
        root.addView(own, new FrameLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT));
        if (old != null) root.removeView(old);
        if (web != null) web.setVisibility(View.INVISIBLE);
        own.requestFocus();
    }

    private void hide() {
        closeKeyboard();
        root.removeView(own);
        own = null;
        shown = Shown.PAGE;
        web.setVisibility(View.VISIBLE);
        web.requestFocus();
    }

    private void closeKeyboard() {
        getSystemService(InputMethodManager.class).hideSoftInputFromWindow(root.getWindowToken(), 0);
    }

    private void start(int problem, String text, String code) {
        show(Shown.START, screens.start(text, code, problem, address != null));
    }

    private void ask(Address read, String code) {
        asked = read;
        askedCode = code;
        show(Shown.ASK, screens.ask(Address.host(read.address)));
    }

    /**
     * {@code ownapp://pair?address=&code=}. Any page and any app can send one, so
     * it does no more than fill in what the owner is asked about.
     */
    private boolean link(Intent intent) {
        Uri link = intent.getData();
        // Android sends the last one again when the app is opened from the overview.
        boolean old = (intent.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0;
        if (old || link == null || !link.isHierarchical()
                || !"ownapp".equals(link.getScheme()) || !"pair".equals(link.getHost())) {
            return false;
        }
        String text = link.getQueryParameter("address");
        String code = link.getQueryParameter("code");
        look(text == null ? "" : text, code == null ? "" : code);
        return true;
    }

    @Override
    public void look(String text, String code) {
        Address read = Address.read(text, debug);
        boolean typed = !code.trim().isEmpty();
        String good = typed ? Address.code(code) : read.code;
        if (read.refused == Address.Refused.HTTP) start(R.string.refused_http, text, code);
        else if (read.refused != null) start(R.string.refused_other, text, code);
        else if (typed && good == null) start(R.string.refused_code, text, code);
        else ask(read, good);
    }

    @Override
    public void yes() {
        if (asked == null) return;
        address = asked.address;
        settings.edit().putString(ADDRESS, address).apply();
        String where = askedCode == null ? "" : "#/pair/" + askedCode;
        asked = null;
        askedCode = null;
        open(where);
    }

    @Override
    public void change() {
        start(0, address == null ? "" : address, "");
    }

    @Override
    public void back() {
        if (ready) hide();
        else if (address != null) open(place);
        else leave.run();
    }

    @Override
    public void again() {
        open(place);
    }

    // --- Back -----------------------------------------------------------------

    /** Below Android 13. From there on the system calls {@link #goBack} itself. */
    @Override
    @SuppressLint("GestureBackNavigation")
    public void onBackPressed() {
        goBack();
    }

    /** A sheet that is open, then the page before this one, then out of the app. */
    private void goBack() {
        if (shown == Shown.ASK && !ready) {
            change();
        } else if (asking()) {
            back();
        } else if (shown != Shown.PAGE) {
            leave.run();
        } else {
            WebView page = web;
            clock.removeCallbacks(leave);
            // A page that hangs answers nothing, and Back has to work then too.
            clock.postDelayed(leave, BACK_MS);
            page.evaluateJavascript(CLOSE_SHEET, closed -> {
                clock.removeCallbacks(leave);
                if (page != web || "true".equals(closed)) return;
                if (page.canGoBack()) page.goBack();
                else leave.run();
            });
        }
    }
}
