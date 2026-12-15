# Budget Splitter for Android

The Android app opens the hosted HTTPS Budget Splitter workspace in a restricted WebView. It uses the same accounts and Neon-backed data as the website. An internet connection is required for server operations. Verified account links can open in the app after the hosted association file and signed APK are updated.

## Install a test release

Download the signed APK from the GitHub release or the **Android APK** Actions artifact. On Android, allow installation from the app you used to open the APK if prompted. Only install APKs from the project's trusted release page.

## Build and sign

The GitHub Actions workflow builds a signed release using Java 17, Gradle 8.9 and Android SDK 35. It verifies the APK signature before uploading the artifact. For a local build, install those tools and run `gradle -p android :app:assembleDebug`. App Link verification requires the release signing certificate listed in `src/expense_splitter/web/assetlinks.json`.

Release signing uses the `ANDROID_KEYSTORE_PATH`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS` and `ANDROID_KEY_PASSWORD` environment variables. The GitHub workflow obtains the key and password from encrypted repository secrets.

The Windows setup script `scripts/configure_android_signing.py` creates a PKCS#12 signing key once and configures the GitHub secrets. Keep a secure offline backup of the key and its password. The local password file is protected with Windows DPAPI and can only be decrypted under the same Windows account. Losing the signing key prevents in-place updates to installations signed with it.

To save the recovery password in your password manager, run `python scripts/configure_android_signing.py --copy-recovery-password` from the project directory. Paste it into the password manager and clear the clipboard. Back up `.android-signing/budget-splitter.p12` securely alongside that password.

Increment `versionCode` and `versionName` in `app/build.gradle` for every distributed update. Keep the same application ID and signing key.

## Pilot checks

After deploying the backend and installing the signed APK, connect an Android device with USB debugging enabled. Run `./scripts/check_android_device.ps1 -Launch` from the repository root on Windows with ADB on PATH. Use `-Adb "C:\\path\\to\\adb.exe"` or `-Serial DEVICE_ID` if needed. The script checks installation and reports App Link verification. Complete these manual checks on the phone

1. Sign in, close the app, reopen it, and confirm the account remains signed in. Sign out and confirm reopening requires sign-in.
2. Open a trip, open a dialog, and use Android Back. Confirm the dialog closes, then Back returns to My trips.
3. Export CSV and a trip backup using the system save picker. Open both files and restore the backup as a new trip.
4. Request a password reset, open the email link, and confirm it opens Budget Splitter. Set a new password and sign in. Check email verification links too.
5. Switch through all themes and check status and navigation bar colors.
6. Check JPY, USD and KWD expenses and splits. Confirm balances and settlements add up.

Android App Links may open in the browser if verification is pending or the user has disabled supported links. Check Android Settings → Apps → Budget Splitter → Open by default. The hosted site remains subject to Render Free cold starts.
