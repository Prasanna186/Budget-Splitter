package app.budgetsplitter.mobile;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.util.Base64;
import android.view.Gravity;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.Arrays;
import java.util.Collections;
import org.json.JSONObject;

public class MainActivity extends Activity {
    private static final String HOST = "budget-splitter-u92s.onrender.com";
    private static final String HOME = "https://" + HOST + "/";
    private static final int PICK_IMAGE = 41;
    private static final int SAVE_DOCUMENT = 42;
    private static final int MAX_DOWNLOAD = 20 * 1024 * 1024;
    private WebView web;
    private FrameLayout root;
    private LinearLayout errorPanel;
    private ProgressBar progress;
    private ValueCallback<Uri[]> fileCallback;
    private byte[] pendingDownload;
    private boolean pickingBackup;
    private boolean handlingBack;

    private boolean trusted(Uri uri) {
        return "https".equalsIgnoreCase(uri.getScheme())
            && HOST.equalsIgnoreCase(uri.getHost())
            && (uri.getPort() == -1 || uri.getPort() == 443)
            && uri.getUserInfo() == null;
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(Color.rgb(49, 119, 114));
        root = new FrameLayout(this);
        if (android.os.Build.VERSION.SDK_INT >= 35) {
            getWindow().setDecorFitsSystemWindows(false);
            root.setOnApplyWindowInsetsListener((view, insets) -> {
                android.graphics.Insets bars = insets.getInsets(
                    android.view.WindowInsets.Type.systemBars() | android.view.WindowInsets.Type.displayCutout());
                view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
                return insets;
            });
        }
        if (android.os.Build.VERSION.SDK_INT >= 29) {
            getWindow().setNavigationBarContrastEnforced(false);
        }
        setBarColor(Color.parseColor("#f6eee3"));
        web = new WebView(this);
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setUserAgentString(settings.getUserAgentString() + " BudgetSplitterAndroid/1");
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setSafeBrowsingEnabled(true);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        WebView.setWebContentsDebuggingEnabled(false);
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            WebViewCompat.addWebMessageListener(web, "BudgetNative", Collections.singleton("https://" + HOST),
                (view, message, origin, mainFrame, reply) -> {
                    if (!mainFrame || !trusted(origin)) return;
                    try {
                        String raw = message.getData();
                        if (raw == null || raw.length() > MAX_DOWNLOAD * 4 / 3 + 4096) return;
                        JSONObject payload = new JSONObject(raw);
                        if ("theme".equals(payload.optString("type"))) {
                            String color = payload.optString("color");
                            if (color.matches("#[0-9a-fA-F]{6}")) setBarColor(Color.parseColor(color));
                        } else if ("session".equals(payload.optString("type"))) {
                            CookieManager.getInstance().flush();
                        } else if ("clear-session".equals(payload.optString("type"))) {
                            CookieManager cookies = CookieManager.getInstance();
                            cookies.setCookie(HOME, "budget_split_session=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax",
                                    value -> cookies.flush());
                        } else if ("download".equals(payload.optString("type"))) {
                            saveDocument(payload);
                        }
                    } catch (Exception ignored) { }
                });
        }
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (trusted(uri)) return false;
                if (request.isForMainFrame() && request.hasGesture()) {
                    String scheme = uri.getScheme();
                    if ("https".equalsIgnoreCase(scheme) || "mailto".equalsIgnoreCase(scheme)
                            || "tel".equalsIgnoreCase(scheme)) {
                        try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); }
                        catch (ActivityNotFoundException ignored) { }
                    }
                }
                return true;
            }
            @Override public void onPageStarted(WebView view, String url, android.graphics.Bitmap icon) {
                progress.setVisibility(View.VISIBLE);
                errorPanel.setVisibility(View.GONE);
            }
            @Override public void onPageFinished(WebView view, String url) {
                progress.setVisibility(View.GONE);
                if (trusted(Uri.parse(url))) view.evaluateJavascript("window.budgetSplitterSyncTheme?.()", null);
            }
            @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) showError();
            }
            @Override public void onReceivedHttpError(WebView view, WebResourceRequest request,
                    android.webkit.WebResourceResponse response) {
                if (request.isForMainFrame() && response.getStatusCode() >= 500) showError();
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                    FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                String accepts = String.join(",", params.getAcceptTypes());
                pickingBackup = accepts.contains("json");
                Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                picker.addCategory(Intent.CATEGORY_OPENABLE);
                if (pickingBackup) {
                    picker.setType("*/*");
                } else picker.setType("image/*");
                try { startActivityForResult(picker, PICK_IMAGE); }
                catch (ActivityNotFoundException ex) {
                    fileCallback.onReceiveValue(null);
                    fileCallback = null;
                }
                return true;
            }
        });
        progress = new ProgressBar(this);
        root.addView(progress, new FrameLayout.LayoutParams(-2, -2, Gravity.TOP | Gravity.CENTER_HORIZONTAL));
        errorPanel = new LinearLayout(this);
        errorPanel.setOrientation(LinearLayout.VERTICAL);
        errorPanel.setGravity(Gravity.CENTER);
        errorPanel.setBackgroundColor(Color.rgb(245, 247, 243));
        TextView message = new TextView(this);
        message.setText("Could not connect to Budget Splitter. Check your internet connection and try again.");
        message.setTextSize(17);
        message.setGravity(Gravity.CENTER);
        message.setPadding(32, 24, 32, 24);
        errorPanel.addView(message);
        Button retry = new Button(this);
        retry.setText("Try again");
        retry.setOnClickListener(v -> web.loadUrl(HOME));
        errorPanel.addView(retry);
        errorPanel.setVisibility(View.GONE);
        root.addView(errorPanel, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);
        web.loadUrl(accountUrl(getIntent()) == null ? HOME : accountUrl(getIntent()).toString());
    }

    private Uri accountUrl(Intent intent) {
        Uri uri = intent == null ? null : intent.getData();
        if (uri == null || !trusted(uri)) return null;
        String path = uri.getPath();
        return "/account/reset".equals(path) || "/account/verify".equals(path) ? uri : null;
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        Uri uri = accountUrl(intent);
        if (uri != null) web.loadUrl(uri.toString());
    }

    private void setBarColor(int color) {
        getWindow().setStatusBarColor(color);
        getWindow().setNavigationBarColor(color);
        root.setBackgroundColor(color);
        double luminance = (0.299 * Color.red(color) + 0.587 * Color.green(color) + 0.114 * Color.blue(color)) / 255;
        int flags = getWindow().getDecorView().getSystemUiVisibility();
        int light = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        getWindow().getDecorView().setSystemUiVisibility(luminance > 0.6 ? flags | light : flags & ~light);
    }

    private void saveDocument(JSONObject payload) throws Exception {
        if (pendingDownload != null) return;
        String mime = payload.optString("mime");
        if (!"text/csv".equals(mime) && !"application/json".equals(mime)) return;
        String filename = payload.optString("filename").replaceAll("[^\\p{L}\\p{N}._-]", "-");
        if (filename.isEmpty() || filename.length() > 120 || filename.startsWith(".")) return;
        byte[] data = Base64.decode(payload.getString("data"), Base64.DEFAULT);
        if (data.length == 0 || data.length > MAX_DOWNLOAD) return;
        Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType(mime);
        intent.putExtra(Intent.EXTRA_TITLE, filename);
        pendingDownload = data;
        try { startActivityForResult(intent, SAVE_DOCUMENT); }
        catch (ActivityNotFoundException ex) {
            pendingDownload = null;
            Toast.makeText(this, "No document picker available.", Toast.LENGTH_LONG).show();
        }
    }

    @Override protected void onPause() {
        CookieManager.getInstance().flush();
        super.onPause();
    }

    private void showError() {
        progress.setVisibility(View.GONE);
        errorPanel.setVisibility(View.VISIBLE);
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == SAVE_DOCUMENT) {
            if (result == RESULT_OK && data != null && data.getData() != null && pendingDownload != null) {
                try (OutputStream output = getContentResolver().openOutputStream(data.getData())) {
                    if (output == null) throw new java.io.IOException("Cannot open document");
                    output.write(pendingDownload);
                    Toast.makeText(this, "File saved.", Toast.LENGTH_SHORT).show();
                } catch (Exception ex) {
                    Toast.makeText(this, "Could not save the file.", Toast.LENGTH_LONG).show();
                }
            }
            pendingDownload = null;
            return;
        }
        if (request != PICK_IMAGE || fileCallback == null) return;
        Uri selected = data == null ? null : data.getData();
        Uri[] resultUris = null;
        if (result == RESULT_OK && selected != null && "content".equals(selected.getScheme())) {
            String type = getContentResolver().getType(selected);
            if (pickingBackup || "image/jpeg".equals(type) || "image/png".equals(type) || "image/webp".equals(type)) {
                try (InputStream stream = getContentResolver().openInputStream(selected)) {
                    int size = 0;
                    byte[] buffer = new byte[8192];
                    int read;
                    int limit = pickingBackup ? MAX_DOWNLOAD : 5 * 1024 * 1024;
                    while (stream != null && (read = stream.read(buffer)) != -1 && size <= limit) {
                        size += read;
                    }
                    if (size > 0 && size <= limit) resultUris = new Uri[]{selected};
                } catch (Exception ignored) { }
            }
        }
        fileCallback.onReceiveValue(resultUris);
        fileCallback = null;
    }

    @Override public void onBackPressed() {
        if (handlingBack) return;
        handlingBack = true;
        web.evaluateJavascript("Boolean(window.budgetSplitterHandleBack?.())", handled -> {
            handlingBack = false;
            if ("true".equals(handled)) return;
            if (web.canGoBack()) web.goBack();
            else super.onBackPressed();
        });
    }
}
