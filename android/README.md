# Budget Splitter for Android

The Android app opens the hosted HTTPS Budget Splitter workspace in a restricted WebView. It uses the same accounts and Neon-backed data as the website. Account email links open in the browser. An internet connection is required for initial sign-in and server operations.

## Install a test release

Download the signed APK from the GitHub release or the **Android APK** Actions artifact. On Android, allow installation from the app you used to open the APK if prompted. Only install APKs from the project's trusted release page.

## Build and sign

The GitHub Actions workflow builds a signed release using Java 17, Gradle 8.9 and Android SDK 35. It verifies the APK signature before uploading the artifact. For a local build, install those tools and run `gradle -p android :app:assembleDebug`.

Release signing uses the `ANDROID_KEYSTORE_PATH`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS` and `ANDROID_KEY_PASSWORD` environment variables. The GitHub workflow obtains the key and password from encrypted repository secrets.

The Windows setup script `scripts/configure_android_signing.py` creates a PKCS#12 signing key once and configures the GitHub secrets. Keep a secure offline backup of the key and its password. The local password file is protected with Windows DPAPI and can only be decrypted under the same Windows account. Losing the signing key prevents in-place updates to installations signed with it.

To save the recovery password in your password manager, run `python scripts/configure_android_signing.py --copy-recovery-password` from the project directory. Paste it into the password manager and clear the clipboard. Back up `.android-signing/budget-splitter.p12` securely alongside that password.

Increment `versionCode` and `versionName` in `app/build.gradle` for every distributed update. Keep the same application ID and signing key.

## Pilot checks

Test sign-in, email verification and reset in the browser, trip creation, expense entry, receipt selection, settlement summaries, and reopening the app on a real Android device. The hosted site remains subject to Render Free cold starts. Browser-only downloads such as CSV and backup exports should be used from the website until native download support is added.
