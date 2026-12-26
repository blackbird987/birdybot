package app.own.shell;

import android.app.Activity;
import android.content.res.ColorStateList;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup.LayoutParams;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/**
 * The screens this app has itself, in the look of the page: the first start,
 * the question about an address, and what shows while there is no page. The
 * desktop has the same ones, with the same words, in {@code shells/desktop/local/}.
 */
final class Screens {
    /** What the owner can do on them. */
    interface Actions {
        void look(String text, String code);

        void yes();

        void change();

        void back();

        void again();
    }

    private final Activity activity;
    private final Actions actions;

    Screens(Activity activity, Actions actions) {
        this.activity = activity;
        this.actions = actions;
    }

    /** {@code problem} is a text, or 0 for none. */
    View start(String text, String code, int problem, boolean back) {
        LinearLayout list = list();
        title(list, R.string.start_title);
        text(list, activity.getString(R.string.start_text));
        EditText address = field(list, R.string.start_address, text,
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI, EditorInfo.IME_ACTION_NEXT);
        EditText typed = field(list, R.string.start_code, code,
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS,
                EditorInfo.IME_ACTION_GO);
        Runnable look = () -> actions.look(address.getText().toString(), typed.getText().toString());
        typed.setOnEditorActionListener((view, action, event) -> {
            if (action != EditorInfo.IME_ACTION_GO) return false;
            look.run();
            return true;
        });
        if (problem != 0) {
            TextView said = line(list, activity.getString(problem), 15, R.color.fail, 16);
            said.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_ASSERTIVE);
        }
        button(list, R.string.start_next, true, look);
        if (back) button(list, R.string.back, false, actions::back);
        return screen(list);
    }

    View ask(String host) {
        LinearLayout list = list();
        title(list, R.string.ask_title);
        host(list, host);
        text(list, activity.getString(R.string.ask_text));
        button(list, R.string.ask_yes, true, actions::yes);
        button(list, R.string.ask_no, false, actions::change);
        return screen(list);
    }

    View waiting(String host) {
        LinearLayout list = list();
        title(list, R.string.wait_title);
        host(list, host);
        return screen(list);
    }

    View offline(String host, boolean crashed) {
        LinearLayout list = list();
        title(list, crashed ? R.string.crashed_title : R.string.offline_title);
        host(list, host);
        if (!crashed) text(list, activity.getString(R.string.offline_text));
        button(list, R.string.again, true, actions::again);
        button(list, R.string.change, false, actions::change);
        return screen(list);
    }

    // --- what they are made of ----------------------------------------------

    private View screen(LinearLayout list) {
        ScrollView screen = new ScrollView(activity);
        screen.setBackgroundColor(activity.getColor(R.color.background));
        screen.setFillViewport(true);
        // Otherwise the first field takes the focus, and the keyboard with it.
        screen.setFocusableInTouchMode(true);
        screen.setDescendantFocusability(ScrollView.FOCUS_BEFORE_DESCENDANTS);
        // What lies below gets no touches.
        screen.setClickable(true);
        screen.addView(list, new FrameLayout.LayoutParams(
                LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT, Gravity.CENTER_HORIZONTAL));
        return screen;
    }

    private LinearLayout list() {
        int most = dp(440);
        LinearLayout list = new LinearLayout(activity) {
            @Override
            protected void onMeasure(int width, int height) {
                boolean wide = MeasureSpec.getSize(width) > most;
                super.onMeasure(wide ? MeasureSpec.makeMeasureSpec(most, MeasureSpec.EXACTLY) : width, height);
            }
        };
        list.setOrientation(LinearLayout.VERTICAL);
        list.setGravity(Gravity.CENTER_VERTICAL);
        list.setPadding(dp(24), dp(24), dp(24), dp(24));
        return list;
    }

    private void title(LinearLayout list, int text) {
        TextView title = line(list, activity.getString(text), 22, R.color.foreground, 0);
        title.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        title.setAccessibilityHeading(true);
    }

    private void text(LinearLayout list, String text) {
        line(list, text, 15, R.color.medium, 12);
    }

    private void host(LinearLayout list, String host) {
        TextView shown = line(list, host, 15, R.color.foreground, 16);
        shown.setTypeface(Typeface.MONOSPACE);
        shown.setBackground(box(R.color.card));
        shown.setPadding(dp(14), dp(12), dp(14), dp(12));
    }

    private TextView line(LinearLayout list, String text, int size, int color, int above) {
        TextView line = new TextView(activity);
        line.setText(text);
        line.setTextSize(TypedValue.COMPLEX_UNIT_SP, size);
        line.setTextColor(activity.getColor(color));
        line.setLineSpacing(0, 1.25f);
        add(list, line, above);
        return line;
    }

    private EditText field(LinearLayout list, int label, String text, int type, int action) {
        TextView name = line(list, activity.getString(label), 13, R.color.medium, 16);
        EditText field = new EditText(activity);
        field.setId(View.generateViewId());
        name.setLabelFor(field.getId());
        field.setInputType(type);
        field.setImeOptions(action | EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        field.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        field.setText(text);
        field.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        field.setTextColor(activity.getColor(R.color.foreground));
        field.setBackground(box(R.color.card));
        field.setPadding(dp(14), dp(12), dp(14), dp(12));
        field.setMinHeight(dp(48));
        add(list, field, 6);
        return field;
    }

    private void button(LinearLayout list, int text, boolean main, Runnable action) {
        Button button = new Button(activity);
        button.setText(text);
        button.setAllCaps(false);
        button.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        button.setTextColor(activity.getColor(main ? R.color.background : R.color.foreground));
        button.setBackground(new RippleDrawable(
                ColorStateList.valueOf(activity.getColor(R.color.touched)), box(main ? R.color.foreground : R.color.button), null));
        button.setStateListAnimator(null);
        button.setMinHeight(dp(48));
        button.setOnClickListener(view -> action.run());
        add(list, button, main ? 24 : 10);
    }

    private void add(LinearLayout list, View view, int above) {
        LinearLayout.LayoutParams place = new LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT);
        place.topMargin = dp(above);
        list.addView(view, place);
    }

    private Drawable box(int color) {
        GradientDrawable box = new GradientDrawable();
        box.setColor(activity.getColor(color));
        box.setCornerRadius(dp(13));
        if (color != R.color.foreground) box.setStroke(dp(1), activity.getColor(R.color.border));
        return box;
    }

    private int dp(int size) {
        return Math.round(size * activity.getResources().getDisplayMetrics().density);
    }
}
