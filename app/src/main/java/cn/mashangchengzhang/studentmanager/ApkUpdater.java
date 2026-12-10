package cn.mashangchengzhang.studentmanager;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.BooleanSupplier;

import javax.net.ssl.HttpsURLConnection;

final class ApkUpdater implements AutoCloseable {
    private static final long CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000L;
    private static final int MAX_MANIFEST_BYTES = 16 * 1024;
    private static final long MAX_APK_BYTES = 512L * 1024 * 1024;
    private final Activity activity;
    private final BooleanSupplier kioskLocked;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable automaticCheck = this::checkAtStartup;
    private volatile Release available;
    private volatile boolean closed;
    private boolean manualOperation;

    ApkUpdater(Activity activity, BooleanSupplier kioskLocked) {
        this.activity = activity;
        this.kioskLocked = kioskLocked;
    }

    void checkAtStartup() {
        if (!closed && !BuildConfig.DEBUG) {
            worker.execute(() -> {
                try {
                    available = check();
                } catch (Exception ignored) {
                    // The update service is optional, including when the device is offline.
                }
            });
            handler.postDelayed(automaticCheck, CHECK_INTERVAL_MS);
        }
    }

    String summary() {
        Release release = available;
        return "当前版本 " + BuildConfig.VERSION_NAME
                + (release == null ? "" : " · 可更新到 " + release.versionName);
    }

    void openSettings() {
        if (closed || manualOperation) return;
        manualOperation = true;
        AtomicBoolean canceled = new AtomicBoolean();
        AlertDialog progress = new AlertDialog.Builder(activity).setTitle("检查应用更新")
                .setMessage("正在读取最新版本…")
                .setNegativeButton("取消", (dialog, which) -> canceled.set(true)).create();
        progress.setOnCancelListener(dialog -> canceled.set(true));
        progress.show();
        worker.execute(() -> {
            try {
                Release release = check();
                available = release;
                activity.runOnUiThread(() -> {
                    manualOperation = false;
                    if (!finishProgress(progress, canceled)) return;
                    if (release == null) {
                        message("当前已是最新版本");
                    } else {
                        String details = summary() + "\n\n请在无人签到时安装。安装期间应用会暂时关闭。";
                        if (!release.notes.isEmpty()) details += "\n\n" + release.notes;
                        new AlertDialog.Builder(activity).setTitle("发现新版本").setMessage(details)
                                .setNegativeButton("稍后", null)
                                .setPositiveButton("下载并安装", (dialog, which) -> download(release))
                                .show();
                    }
                });
            } catch (Exception ignored) {
                activity.runOnUiThread(() -> {
                    manualOperation = false;
                    if (finishProgress(progress, canceled)) {
                        message("暂时无法检查更新，请联网后重试。签到可继续使用。");
                    }
                });
            }
        });
    }

    private Release check() throws Exception {
        HttpsURLConnection connection = connect("update.json");
        try (InputStream input = connection.getInputStream();
             ByteArrayOutputStream bytes = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[4096];
            for (int count; (count = input.read(buffer)) != -1; ) {
                if (bytes.size() + count > MAX_MANIFEST_BYTES) throw new IOException("Manifest too large");
                bytes.write(buffer, 0, count);
            }
            JSONObject manifest = new JSONObject(bytes.toString(StandardCharsets.UTF_8.name()));
            if (!activity.getPackageName().equals(manifest.getString("applicationId"))) {
                throw new IOException("Unexpected application");
            }
            int version = manifest.getInt("versionCode");
            return version > BuildConfig.VERSION_CODE ? new Release(version, manifest) : null;
        } finally {
            connection.disconnect();
        }
    }

    private HttpsURLConnection connect(String fileName) throws IOException {
        HttpsURLConnection connection = (HttpsURLConnection) new URL(BuildConfig.APK_UPDATE_BASE_URL + fileName).openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setUseCaches(false);
        connection.setConnectTimeout(8000);
        connection.setReadTimeout(15000);
        if (connection.getResponseCode() != 200) {
            connection.disconnect();
            throw new IOException("Update request failed");
        }
        return connection;
    }

    private void download(Release release) {
        if (closed || manualOperation || !canInstall()) return;
        manualOperation = true;
        AtomicBoolean canceled = new AtomicBoolean();
        AlertDialog progress = new AlertDialog.Builder(activity)
                .setTitle("正在下载更新").setMessage("请保持联网，下载完成后由 Android 确认安装。")
                .setNegativeButton("取消", (dialog, which) -> canceled.set(true)).create();
        progress.setOnCancelListener(dialog -> canceled.set(true));
        progress.show();
        worker.execute(() -> {
            try {
                File file = stage(release, canceled);
                activity.runOnUiThread(() -> {
                    manualOperation = false;
                    if (finishProgress(progress, canceled) && canInstall()) install(file);
                });
            } catch (Exception ignored) {
                activity.runOnUiThread(() -> {
                    manualOperation = false;
                    if (finishProgress(progress, canceled)) {
                        message("下载或校验失败，请稍后重试。当前版本可继续使用。");
                    }
                });
            }
        });
    }

    private boolean finishProgress(AlertDialog progress, AtomicBoolean canceled) {
        if (closed || activity.isFinishing()) return false;
        boolean inForeground = progress.getWindow() != null
                && progress.getWindow().getDecorView().hasWindowFocus();
        progress.dismiss();
        return !canceled.get() && inForeground;
    }

    private boolean canInstall() {
        if (kioskLocked.getAsBoolean()) {
            message("请先退出签到专用锁定模式，再安装更新。");
            return false;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                && !activity.getPackageManager().canRequestPackageInstalls()) {
            new AlertDialog.Builder(activity).setTitle("允许安装更新")
                    .setMessage("请在系统设置中允许此应用安装更新，然后返回「设备设置」重试。")
                    .setNegativeButton("取消", null)
                    .setPositiveButton("打开系统设置", (dialog, which) -> {
                        try {
                            activity.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                    Uri.parse("package:" + activity.getPackageName())));
                        } catch (RuntimeException ignored) {
                            message("无法打开系统安装权限设置，请联系管理员。");
                        }
                    }).show();
            return false;
        }
        return true;
    }

    private File stage(Release release, AtomicBoolean canceled) throws Exception {
        File directory = new File(activity.getCacheDir(), ApkUpdateFileProvider.DIRECTORY);
        if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("Cache unavailable");
        File ready = new File(directory, release.sha256 + ".apk");
        if (ready.isFile()) {
            verifyPackage(ready, release);
            return ready;
        }
        File temporary = File.createTempFile("download-", ".apk", directory);
        try {
            HttpsURLConnection connection = connect(release.fileName);
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            try (InputStream input = connection.getInputStream();
                 FileOutputStream output = new FileOutputStream(temporary)) {
                byte[] buffer = new byte[64 * 1024];
                long length = 0;
                for (int count; (count = input.read(buffer)) != -1; ) {
                    if (canceled.get() || closed || (length += count) > MAX_APK_BYTES) {
                        throw new IOException("Download stopped");
                    }
                    output.write(buffer, 0, count);
                    digest.update(buffer, 0, count);
                }
            } finally {
                connection.disconnect();
            }
            byte[] expected = new byte[32];
            for (int i = 0; i < expected.length; i++) {
                expected[i] = (byte) Integer.parseInt(release.sha256.substring(i * 2, i * 2 + 2), 16);
            }
            if (!MessageDigest.isEqual(expected, digest.digest())) throw new IOException("Checksum mismatch");
            verifyPackage(temporary, release);
            if (!temporary.renameTo(ready)) throw new IOException("Cannot stage update");
            File[] cached = directory.listFiles((parent, name) -> name.endsWith(".apk") && !name.equals(ready.getName()));
            if (cached != null) for (File old : cached) old.delete();
            return ready;
        } finally {
            temporary.delete();
        }
    }

    @SuppressWarnings("deprecation")
    private void verifyPackage(File file, Release release) throws Exception {
        PackageManager manager = activity.getPackageManager();
        PackageInfo apk = manager.getPackageArchiveInfo(file.getAbsolutePath(), PackageManager.GET_SIGNATURES);
        PackageInfo installed = manager.getPackageInfo(activity.getPackageName(), PackageManager.GET_SIGNATURES);
        if (apk == null || !activity.getPackageName().equals(apk.packageName)
                || apk.versionCode != release.versionCode || apk.signatures == null
                || installed.signatures == null || apk.signatures.length == 0
                || !new HashSet<>(Arrays.asList(apk.signatures)).equals(new HashSet<>(Arrays.asList(installed.signatures)))) {
            throw new IOException("APK does not match installed app");
        }
    }

    private void install(File apk) {
        Uri uri = new Uri.Builder().scheme("content").authority(activity.getPackageName() + ".apk-update")
                .appendPath(apk.getName()).build();
        Intent intent = new Intent(Intent.ACTION_INSTALL_PACKAGE)
                .setDataAndType(uri, ApkUpdateFileProvider.APK_MIME_TYPE)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        intent.setClipData(ClipData.newRawUri("APK update", uri));
        try {
            activity.startActivity(intent);
        } catch (RuntimeException ignored) {
            message("系统安装界面不可用，请联系管理员。");
        }
    }

    private void message(String text) {
        new AlertDialog.Builder(activity).setMessage(text).setPositiveButton("知道了", null).show();
    }

    @Override public void close() {
        closed = true;
        handler.removeCallbacks(automaticCheck);
        worker.shutdownNow();
    }

    private static final class Release {
        final int versionCode;
        final String versionName;
        final String fileName;
        final String sha256;
        final String notes;

        Release(int versionCode, JSONObject manifest) throws Exception {
            this.versionCode = versionCode;
            versionName = manifest.getString("versionName").trim();
            fileName = manifest.getString("apk");
            sha256 = manifest.getString("sha256").toLowerCase(Locale.ROOT);
            notes = manifest.optString("notes", "").trim();
            if (!fileName.matches("[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}\\.apk")
                    || !sha256.matches("[0-9a-f]{64}") || versionName.isEmpty()
                    || versionName.length() > 80 || notes.length() > 2000) {
                throw new IOException("Invalid release metadata");
            }
        }
    }
}
