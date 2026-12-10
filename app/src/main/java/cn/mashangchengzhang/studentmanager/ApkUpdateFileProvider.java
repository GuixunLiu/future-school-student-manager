package cn.mashangchengzhang.studentmanager;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;

import java.io.File;
import java.io.FileNotFoundException;

/** Grants the system installer read access to one APK in the private cache. */
public final class ApkUpdateFileProvider extends ContentProvider {
    static final String DIRECTORY = "apk-updates";
    static final String APK_MIME_TYPE = "application/vnd.android.package-archive";

    @Override public boolean onCreate() { return true; }

    @Override public String getType(Uri uri) { return APK_MIME_TYPE; }

    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        String name = uri.getLastPathSegment();
        if (!"r".equals(mode) || uri.getPathSegments().size() != 1
                || name == null || !name.matches("[0-9a-f]{64}\\.apk")) {
            throw new FileNotFoundException("Invalid update APK");
        }
        File directory = new File(getContext().getCacheDir(), DIRECTORY);
        return ParcelFileDescriptor.open(new File(directory, name), ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override public Cursor query(Uri uri, String[] projection, String selection, String[] args, String sort) {
        return null;
    }
    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri uri, ContentValues values, String selection, String[] args) {
        throw new UnsupportedOperationException();
    }
    @Override public int delete(Uri uri, String selection, String[] args) { throw new UnsupportedOperationException(); }
}
