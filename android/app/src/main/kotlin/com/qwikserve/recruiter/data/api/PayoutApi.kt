package com.qwikserve.recruiter.data.api

import okhttp3.MultipartBody
import okhttp3.RequestBody
import okhttp3.ResponseBody
import retrofit2.Response
import retrofit2.http.Body
import retrofit2.http.Field
import retrofit2.http.FormUrlEncoded
import retrofit2.http.GET
import retrofit2.http.Multipart
import retrofit2.http.POST
import retrofit2.http.PATCH
import retrofit2.http.Part
import retrofit2.http.Path
import retrofit2.http.Query
import retrofit2.http.Streaming

/** The recruiter-facing slice of the payout server (docs/RECRUITER_API.md). */
interface PayoutApi {

    @FormUrlEncoded
    @POST("auth/login")
    suspend fun login(
        @Field("username") username: String,
        @Field("password") password: String,
        @Field("device") device: String,
    ): TokenOut

    @POST("auth/refresh")
    suspend fun refresh(@Body body: RefreshIn): TokenOut

    @POST("auth/logout")
    suspend fun logout(@Body body: LogoutIn): Response<Unit>

    @GET("auth/me")
    suspend fun me(): UserOut

    /** Email a 6-digit reset code. Accepts an email or a phone number; the code
     *  always goes to the account's email address. */
    @POST("auth/forgot-password")
    suspend fun forgotPassword(@Body body: ForgotPasswordIn): OkOut

    @POST("auth/reset-password")
    suspend fun resetPassword(@Body body: ResetPasswordIn): OkOut

    /** Minimum eight characters. On success the server revokes every other
     *  session, so the recruiter has to sign in again on their other phone. */
    @POST("auth/change-password")
    suspend fun changePassword(@Body body: ChangePasswordIn): OkOut

    @GET("app/bootstrap")
    suspend fun bootstrap(): Bootstrap

    @GET("app/todo")
    suspend fun todo(@Query("zone") zone: String? = null): Todo

    @GET("app/my-recruiting")
    suspend fun myRecruiting(): MyRecruiting

    @POST("app/location")
    suspend fun location(@Body body: LocationIn): LocationAck

    @GET("riders")
    suspend fun riders(
        @Query("q") q: String? = null,
        @Query("company") company: String? = null,
        @Query("active") active: Boolean? = null,
        /** all | working | idle — the worked rule. The sync pulls "all" and
         *  filters in Room, so the Riders tab works with no signal. */
        @Query("activity") activity: String? = null,
        @Query("limit") limit: Int? = null,
        @Query("offset") offset: Int? = null,
    ): Response<List<RiderOut>>

    @GET("persons/{id}")
    suspend fun person(@Path("id") personId: Long): PersonOut

    @POST("riders")
    suspend fun createRider(@Body body: RiderIn): RiderOut

    /**
     * Edit one rider id. The server has always let a recruiter write these
     * columns — bank account, holder name, IFSC, phone, store, and the roster
     * switch — but nothing in the app ever asked, so a wrong account number
     * meant a message to the office. Salary and re-crediting stay admin-only
     * and are refused with a 403 if ever sent from here.
     *
     * The (rider_id, company) pair is the primary key, hence the query
     * parameter: the same id exists at more than one company.
     */
    @PATCH("riders/{rider_id}")
    suspend fun patchRider(
        @Path("rider_id") riderId: String,
        @Query("company") company: String,
        @Body body: RiderPatchBody,
    ): RiderOut

    /** Every document on file for a person, newest first. */
    @GET("persons/{id}/documents")
    suspend fun documents(@Path("id") personId: Long): List<DocumentOut>

    /** A rider's photo (doc_type=photo). The server shrinks and keeps the newest. */
    @Multipart
    @POST("persons/{id}/documents")
    suspend fun uploadDocument(
        @Path("id") personId: Long,
        @Part file: MultipartBody.Part,
        @Part("doc_type") docType: RequestBody,
    ): DocumentOut

    @GET("evs")
    suspend fun evs(
        @Query("status") status: String? = null,
        @Query("zone") zone: String? = null,
        @Query("mine") mine: Boolean? = null,
    ): List<EvUnitOut>

    /** Add a unit the fleet has never seen. With a person_id it is handed over
     *  in the same call. */
    @POST("evs")
    suspend fun createEv(@Body body: EvUnitIn): EvUnitOut

    @POST("evs/assign")
    suspend fun assignEv(@Body body: EvAssignIn): EvActionOut

    /** Retire the unit: off the rider, back to the provider. */
    @POST("evs/return")
    suspend fun returnEv(@Body body: EvReturnIn): EvActionOut

    /** Take it back but keep it — available for the next rider. */
    @POST("evs/to-spare")
    suspend fun evToSpare(@Body body: EvReturnIn): EvActionOut

    /** Assignments this recruiter took back that still need the deposit
     *  answer, each with the report already filed against it, if any. */
    @GET("evs/closeouts/mine")
    suspend fun myCloseouts(@Query("limit") limit: Int? = null): List<CloseoutRow>

    /** What the vehicle came back like: did the deposit go back in cash, and
     *  if not, the damage. An observation, not a settlement — the office's
     *  close-out is still the only thing that moves the money. Re-posting
     *  corrects the previous answer; `sd_returned` with damage owed, and
     *  anything already settled, come back 400 with a sentence to show. */
    @POST("evs/closeouts/{assignment_id}/report")
    suspend fun reportCloseout(
        @Path("assignment_id") assignmentId: Long,
        @Body body: CloseoutReportIn,
    ): CloseoutReport

    /** The damage behind a kept deposit, in a picture. The report is saved
     *  first and this goes up after it: until there is a report the server
     *  answers 404, because a photo of damage nobody has claimed hangs off
     *  nothing. jpeg/png/webp only, 8 MB — we send a shrunk JPEG. */
    @Multipart
    @POST("evs/closeouts/{assignment_id}/photo")
    suspend fun uploadCloseoutPhoto(
        @Path("assignment_id") assignmentId: Long,
        @Part file: MultipartBody.Part,
    ): OkOut

    @GET("evs/maintenance")
    suspend fun maintenance(@Query("ev_id") evId: String? = null): List<MaintenanceOut>

    @POST("evs/maintenance")
    suspend fun openMaintenance(@Body body: MaintenanceIn): MaintenanceOut

    @PATCH("evs/maintenance/{id}")
    suspend fun closeMaintenance(@Path("id") id: Long, @Body body: MaintenanceClose): MaintenanceOut

    /**
     * The vehicle, photographed on its way to the workshop (`kind=out`) or on
     * its way back (`kind=in`). Optional by decision: a recruiter with a dying
     * phone must still be able to log a fault, and a fault nobody logged is
     * worse than one logged without a picture.
     *
     * The maintenance row is saved first — until it exists the server answers
     * 404, because a photo of a fault nobody reported hangs off nothing.
     * jpeg/png/webp, 8 MB; the app sends a shrunk JPEG.
     */
    @Multipart
    @POST("evs/maintenance/{id}/photo")
    suspend fun uploadMaintenancePhoto(
        @Path("id") id: Long,
        @Query("kind") kind: String,
        @Part file: MultipartBody.Part,
    ): OkOut

    @GET("requests")
    suspend fun requests(@Query("status") status: String? = null, @Query("limit") limit: Int? = null): List<MoneyRequest>

    /**
     * Raise a money request. The app could read this list from the start but
     * never had the call that adds to it, so the one thing a recruiter can do
     * about money — ask — had to go through a phone call to the office.
     */
    @POST("requests")
    suspend fun createRequest(@Body body: MoneyRequestIn): MoneyRequest

    @GET("ev-requests")
    suspend fun evRequests(@Query("status") status: String? = null, @Query("limit") limit: Int? = null): List<EvRequest>

    @POST("ev-requests")
    suspend fun createEvRequest(@Body body: EvRequestIn): EvRequest

    @POST("ev-requests/{id}/cancel")
    suspend fun cancelEvRequest(@Path("id") id: Long): EvRequest

    @GET("activity")
    suspend fun activity(@Query("since") since: String? = null, @Query("limit") limit: Int? = null): List<ActivityRow>

    /** Everything that has happened to one rider, newest first — added, EV
     *  handed over, returned, sent for repair, closed out, documents. */
    @GET("app/person/{id}/timeline")
    suspend fun personTimeline(
        @Path("id") personId: Long,
        @Query("limit") limit: Int? = null,
    ): List<TimelineEvent>

    /* ── The recruiter as a subject: numbers, odometer, profile ── */

    @GET("recruiters/me/series")
    suspend fun mySeries(
        @Query("grain") grain: String, // week | month
        @Query("buckets") buckets: Int? = null,
    ): RecruiterSeries

    /** all | working | idle | holding. The first three are one row per rider
     *  id; `holding` is one row per person, to match the EV holder count. */
    /** A head recruiter's zone: one row per recruiter in it. 403 for anyone
     *  who is not a head, so the app only calls it when me.isHead. */
    @GET("app/zone-recruiting")
    suspend fun zoneRecruiting(): ZoneBoard

    @GET("recruiters/me/riders")
    suspend fun myRiders(
        @Query("status") status: String? = null,
        @Query("limit") limit: Int? = null,
    ): List<RecruiterRider>

    @GET("recruiters/me/shift/today")
    suspend fun shiftToday(): ShiftOut

    /** Save a reading. Comes back with the day's row plus any warnings —
     *  an opening below yesterday's close is a note, not a refusal. */
    @POST("recruiters/me/shift")
    suspend fun saveShift(@Body body: ShiftIn): ShiftOut

    /** The dash photo for one half of a day. The reading must be saved first. */
    @Multipart
    @POST("recruiters/me/shift/photo")
    suspend fun uploadShiftPhoto(
        @Query("kind") kind: String, // start | end
        @Query("day") day: String,
        @Part file: MultipartBody.Part,
    ): OkOut

    @GET("recruiters/me/shifts")
    suspend fun myShifts(@Query("days") days: Int? = null): ShiftDays

    /** The monthly totals the fuel claim is paid on. */
    @GET("recruiters/me/shifts/monthly")
    suspend fun myShiftMonths(@Query("months") months: Int? = null): ShiftMonths

    @GET("recruiters/me/profile")
    suspend fun myProfile(): RecruiterProfile

    /** Only the fields sent are written — save section by section. */
    @PATCH("recruiters/me/profile")
    suspend fun updateMyProfile(@Body body: ProfilePatch): RecruiterProfile

    @Multipart
    @POST("recruiters/me/photo")
    suspend fun uploadMyPhoto(@Part file: MultipartBody.Part): OkOut

    /** Notices: the open rider gaps for my zone and the rate cards in force. */
    @GET("notices/feed")
    suspend fun noticeFeed(): NoticeFeed

    /** Everything in the feed now counts as seen; the bell goes quiet. */
    @POST("notices/feed/seen")
    suspend fun noticesSeen(): OkOut

    /** The company's own rate card — a picture or a PDF. */
    @Streaming
    @GET("notices/rate-cards/{id}/file")
    suspend fun rateCardFile(@Path("id") cardId: Long): ResponseBody
}
